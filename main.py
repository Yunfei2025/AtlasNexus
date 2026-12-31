    #!/usr/bin/env python3ow

"""
Main entry point for FIEngine - Financial Engineering Platform
"""

import os
import sys
import logging
import argparse
import socket
import multiprocessing as mp
from datetime import date, datetime
from pathlib import Path

def _pop_account_option(argv: list[str]) -> None:
    """Take ``--account <id>`` out of argv and into FI_ACCOUNT, before anything reads settings.paths."""
    for i, arg in enumerate(argv):
        if arg == "--account" and i + 1 < len(argv):
            os.environ["FI_ACCOUNT"] = argv[i + 1]
            del argv[i:i + 2]
            return
        if arg.startswith("--account="):
            os.environ["FI_ACCOUNT"] = arg.split("=", 1)[1]
            del argv[i]
            return


if __name__ == "__main__":
    _pop_account_option(sys.argv)

from curves.backtest.selection import expand_backfill_btypes

def _configure_stdio() -> None:
    """Best-effort unbuffered text stdio for immediate log output."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        try:
            fileno = stream.fileno()
        except (AttributeError, OSError, ValueError):
            continue
        try:
            setattr(sys, name, open(fileno, mode='w', encoding='utf8', buffering=1, closefd=False))
        except OSError:
            continue


def _should_show_log_window(argv: list[str]) -> bool:
    """Return whether the Tk log window should be shown for this process."""
    env_override = os.environ.get("FI_SHOW_LOG_WINDOW")
    if env_override is not None:
        return env_override.strip().lower() in {"1", "true", "yes", "on"}

    cmd = argv[0] if argv else None
    if sys.platform.startswith("win") and cmd in {None, "daily-web", "intraday-web"}:
        return False
    return True


_configure_stdio()

# Add project root to Python path
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from settings import account

# Module-level logger placeholder; configured in __main__
logger = logging.getLogger(__name__)

_STARTUP_EOD_ARTIFACTS = (
    "CBond-cvref.pkl",
    "TBond-cvref.pkl",
    "TBond-spds.pkl",
)


def _resolve_browser_host() -> str:
    """Return a browser-friendly host for local app launch.

    The web server may bind to ``0.0.0.0`` so it listens on all interfaces,
    but browsers cannot navigate to that address. Prefer a real local IPv4
    address and fall back to localhost.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            host = sock.getsockname()[0]
        if host and not host.startswith("127.") and host != "0.0.0.0":
            return host
    except OSError:
        pass
    return "127.0.0.1"


def _browser_url(port: int) -> str:
    return f"http://{_resolve_browser_host()}:{port}/"


def _file_mtime_date(path: Path) -> date | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).date()
    except FileNotFoundError:
        return None


def _should_run_startup_eod(project_root: Path) -> tuple[bool, str]:
    # Opt-in: the startup EOD is off unless FI_AUTO_EOD=1 (run it manually from
    # Execution Center instead).
    env_override = os.environ.get("FI_AUTO_EOD", "")
    if env_override.strip().lower() not in {"1", "true", "yes", "on"}:
        return False, "disabled by default; set FI_AUTO_EOD=1 to enable"

    from settings.general import DateConfig

    asof = datetime.today().date()
    if not DateConfig.is_cn_workday(asof):
        return False, f"{asof.isoformat()} is not a CN workday"

    try:
        from web.services.artifacts import find_latest_run
    except Exception as exc:
        return True, f"run metadata unavailable ({exc})"

    latest = find_latest_run(mode="eod")
    if latest is None:
        return True, "no prior EOD run found"

    if latest.asof != asof.isoformat() or latest.status != "completed":
        return True, f"latest EOD run is {latest.asof or 'unknown'} with status {latest.status or 'unknown'}"

    from settings.paths import DIR_INPUT

    stale_artifacts = [
        name for name in _STARTUP_EOD_ARTIFACTS
        if _file_mtime_date(Path(DIR_INPUT) / name) != asof
    ]
    if stale_artifacts:
        return True, "stale daily artifacts: " + ", ".join(stale_artifacts)

    return False, f"latest EOD run and core artifacts already match {asof.isoformat()}"


def _launch_startup_eod(project_root: Path) -> bool:
    should_run, reason = _should_run_startup_eod(project_root)
    if not should_run:
        logger.info("Skipping automatic startup EOD: %s", reason)
        return False

    try:
        # Use the same tracked job mechanism as Execution Center. This makes
        # the startup run visible in the UI and prevents a manual EOD launch
        # from duplicating it while it is still using shared artifacts.
        from web.services.jobs import start_engine_job

        job = start_engine_job(argv=["eod", "--update-data"])
        logger.info("Started automatic startup EOD job %s: %s", job.job_id, reason)
        return True
    except Exception:
        logger.exception("Failed to start automatic startup EOD: %s", reason)
        return False


def _parse_date(s: str) -> str:
    """Validate YYYY-MM-DD date strings for CLI."""
    datetime.strptime(s, "%Y-%m-%d")
    return s


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="FIEngine", description="FIEngine - Financial Engineering Platform")
    sub = p.add_subparsers(dest="cmd", required=False)

    sub.add_parser("daily-web", help="Start AtlasNexus Daily Console (Dash, port 8080)")
    sub.add_parser("intraday-web", help="Start AtlasNexus Intraday Console (Dash, port 8081)")

    eod = sub.add_parser("eod", help="Run daily EOD pipeline (engine)")
    eod.add_argument("--asof", type=_parse_date, default=None, help="As-of date YYYY-MM-DD")
    eod.add_argument("--update-data", action="store_true", help="Run retrieve.py updaters before computing")

    intra = sub.add_parser("intraday", help="Run intraday pipeline (engine)")
    intra.add_argument("--asof", type=_parse_date, default=None, help="As-of date YYYY-MM-DD")
    intra.add_argument("--update-data", action="store_true", help="Run intraday retrieve.py updater before computing")

    upd = sub.add_parser("update-data", help="Run data retrieval/update routines (engine)")
    upd.add_argument(
        "--modules",
        nargs="*",
        default=None,
        help="Optional list of module paths to run (defaults to engine defaults)",
    )
    upd.add_argument("--force", action="store_true", help="Force refresh even if data was already updated today")

    refresh = sub.add_parser("refresh", help="Run intraday refresh pipeline (engine)")
    refresh.add_argument("--asof", type=_parse_date, default=None, help="As-of date YYYY-MM-DD")
    refresh.add_argument(
        "--steps",
        nargs="*",
        default=None,
        help="Refresh step names to run (default: all). Choices: rates, otr_ofr, credit, irs, stat",
    )

    sched = sub.add_parser("scheduler", help="Start periodic refresh scheduler during trading hours")
    sched.add_argument("--interval", type=int, default=300, help="Seconds between refresh ticks (default: 300)")
    sched.add_argument("--start-hour", type=int, default=9, help="Trading window start hour (default: 9)")
    sched.add_argument("--end-hour", type=int, default=16, help="Trading window end hour (default: 16)")
    sched.add_argument(
        "--mode",
        choices=["refresh", "intraday"],
        default="refresh",
        help="Pipeline to run each tick (default: refresh)",
    )

    ri = sub.add_parser("refresh-instruments", help="Refresh *-InstrumentInfo.pkl for all bond/futures types")
    ri.add_argument("--asof", type=_parse_date, default=None, help="As-of date YYYY-MM-DD (defaults to previous working day)")

    cb = sub.add_parser("curve-backtest", help="Run curve backtest (curves/backtest)")
    cb.add_argument(
        "--btype",
        choices=["TBond", "CBond", "IRS", "OBond"],
        default="IRS",
        help="Instrument type (default: IRS). OBond expands to LBond/BBond/GBond/MNote.",
    )
    cb.add_argument("--update-list", nargs="*", default=["pool"], dest="update_list",
                    help="Update steps: pool, bonds, cbts (default: pool)")
    cb.add_argument("--start", type=_parse_date, required=True, help="Backtest start date YYYY-MM-DD")
    cb.add_argument("--end", type=_parse_date, required=True, help="Backtest end date YYYY-MM-DD")
    cb.add_argument("--processes", type=int, default=4, help="Parallel workers (default: 4)")

    fa = sub.add_parser("futures-analytics-backfill",
                        help="Refresh futures-db.pkl + rebuild futures-analytics.pkl (IRR/FYTM/CTD/closes history)")
    fa.add_argument("--start", type=_parse_date, default=None, dest="fa_start",
                    help="Start date YYYY-MM-DD (default: all available)")
    fa.add_argument("--end", type=_parse_date, default=None, dest="fa_end",
                    help="End date YYYY-MM-DD (default: today)")
    fa.add_argument("--rewrite", action="store_true",
                    help="Rewrite from scratch instead of incrementally appending")

    fs = sub.add_parser("futures-stats-update",
                        help="Compute Bond-Futures/TermBasis/FuturesSwap spreads → futures-spds.pkl")
    fs.add_argument("--asof", type=_parse_date, default=None, dest="fs_asof",
                    help="As-of date YYYY-MM-DD (default: today)")

    return p

def run_atlasnexus_daily_app():
    """Run AtlasNexus Daily Console (new app, port 8080)."""
    logger.info("Initializing AtlasNexus Daily Console...")
    try:
        # Keep heavy initialization and EOD opt-in, but keep the intraday
        # market refresh enabled by default so Pricer quotes do not go stale.
        # Operators can explicitly disable it with FI_AUTO_REFRESH=0.
        os.environ["FI_AUTO_INITIALISE"] = "0"
        os.environ.setdefault("FI_AUTO_REFRESH", "1")
        onshore = account.is_onshore()
        if not account.mark_running():
            logger.error("The %s server is already running.", account.current_id())
            return
        from settings.paths import DIR_INPUT
        profile = account.load_profiles(DIR_INPUT)[account.current_id()]
        port = int(profile["port"])
        os.environ["FI_AUTO_EOD"] = "0"
        logger.info(
            "Daily Console defaults: FI_AUTO_INITIALISE=0, FI_AUTO_REFRESH=%s, FI_AUTO_EOD=0",
            os.environ["FI_AUTO_REFRESH"],
        )

        from web.apps import atlasnexus_daily
        from web.core.scripts import run_initialise, start_periodic_refresh
        import webbrowser
        from threading import Timer

        logger.info("Starting AtlasNexus Daily Console")
        logger.info("Web server starting... Press Ctrl+C to stop and return to main menu")

        # Stay awake while the console runs: the live monitor, Wind and the phone app (/m) stop if the
        # computer idle-sleeps. FI_KEEP_AWAKE=0 turns this off.
        from utils.keep_awake import keep_awake
        keep_awake()

        if onshore:
            _launch_startup_eod(project_root)

        # Run the daily generation process in the background only when
        # explicitly enabled. Default is OFF for web stability.
        if os.environ.get("FI_AUTO_INITIALISE", "").strip().lower() in {"1", "true", "yes", "on"}:
            import threading

            def _bg_init():
                try:
                    status = run_initialise()
                    logger.info(f"AtlasNexus startup initialisation: {status}")
                except Exception:
                    logger.exception("AtlasNexus background initialisation error")

            threading.Thread(target=_bg_init, daemon=True).start()
        else:
            logger.info("Skipping automatic initialisation by default. Set FI_AUTO_INITIALISE=1 to enable.")

        # Keep intraday market data and derived curves current only when
        # enabled. The default is ON so the Pricer's persisted quote files
        # advance through the trading day; its worker itself waits for market hours.
        if os.environ.get("FI_AUTO_REFRESH", "").strip().lower() in {"1", "true", "yes", "on"}:
            start_periodic_refresh()
        else:
            logger.info("Automatic periodic refresh disabled by FI_AUTO_REFRESH=0.")

        browser_url = _browser_url(port)
        # onshore's cover page links to every account, so only one tab opens when both start together
        if onshore or os.environ.get("FI_OPEN_BROWSER") == "1":
            logger.info(f"Opening AtlasNexus Daily Console in browser: {browser_url}")
            Timer(1.5, lambda: webbrowser.open_new(browser_url)).start()
        else:
            logger.info("%s account at %s", profile["label"], browser_url)

        try:
            # Single-threaded serving is slower but significantly more stable
            # when callbacks touch native extensions or non-thread-safe libs.
            atlasnexus_daily.app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False, threaded=False)
        except KeyboardInterrupt:
            logger.info("AtlasNexus Daily Console stopped by user")
        except Exception:
            logger.exception("❌ AtlasNexus Daily Console runtime error")

    except ImportError:
        logger.exception("❌ Failed to import AtlasNexus Daily app")
        logger.info("Make sure all dependencies are installed: pip install -r requirements/production.txt")
    except Exception:
        logger.exception("❌ Failed to start AtlasNexus Daily Console")


def run_atlasnexus_intraday_app():
    """Run AtlasNexus Intraday Console (new app, port 8081)."""
    logger.info("Initializing AtlasNexus Intraday Console...")
    try:
        from web.apps import atlasnexus_intraday

        logger.info("🚀 Starting AtlasNexus Intraday Console")
        logger.info("Web server starting... Press Ctrl+C to stop and return to main menu")

        try:
            atlasnexus_intraday.app.run(host="0.0.0.0", port=8081, debug=False, use_reloader=False)
        except KeyboardInterrupt:
            logger.info("👋 AtlasNexus Intraday Console stopped by user")
        except Exception:
            logger.exception("❌ AtlasNexus Intraday Console runtime error")

    except ImportError:
        logger.exception("❌ Failed to import AtlasNexus Intraday app")
        logger.info("Make sure all dependencies are installed: pip install -r requirements/production.txt")
    except Exception:
        logger.exception("❌ Failed to start AtlasNexus Intraday Console")

def main():
    """Main entrypoint.

    Default behavior (no args): start the FI dashboard.
    Use subcommands to run EOD/intraday pipelines and data updates.
    """

    parser = _build_parser()
    args = parser.parse_args(sys.argv[1:])
    if not account.is_onshore() and args.cmd not in {None, "daily-web"}:
        parser.error("only daily-web runs for another account; data, EOD and backtest jobs belong to onshore")

    logger.info("=" * 60)
    logger.info(" AtlasNexus - Systematic Investment Platform")
    logger.info("=" * 60)

    # Default: start the main daily console.
    if not getattr(args, "cmd", None):
        run_atlasnexus_daily_app()
        return

    if args.cmd == "daily-web":
        run_atlasnexus_daily_app()
        return

    if args.cmd == "intraday-web":
        run_atlasnexus_intraday_app()
        return

    if args.cmd == "refresh-instruments":
        from curves.utils.retrieve import updateInstrumentDef
        asof = getattr(args, "asof", None)
        print(f"Refreshing instrument definitions (asof={asof or 'previous working day'})...")
        updateInstrumentDef(asof=asof, on_demand=True)
        print("Instrument definitions updated.")
        return

    # Engine-driven orchestration
    if args.cmd in {"eod", "intraday", "update-data", "refresh", "scheduler"}:
        from engine.cli import main as engine_main

        engine_argv: list[str] = [args.cmd]
        if getattr(args, "asof", None):
            engine_argv.extend(["--asof", args.asof])
        if getattr(args, "update_data", False):
            engine_argv.append("--update-data")
        if args.cmd == "update-data" and getattr(args, "modules", None):
            engine_argv.extend(["--modules", *args.modules])
        if args.cmd == "update-data" and getattr(args, "force", False):
            engine_argv.append("--force")
        if args.cmd == "refresh" and getattr(args, "steps", None):
            engine_argv.extend(["--steps", *args.steps])
        if args.cmd == "scheduler":
            engine_argv.extend(["--interval", str(args.interval)])
            engine_argv.extend(["--start-hour", str(args.start_hour)])
            engine_argv.extend(["--end-hour", str(args.end_hour)])
            engine_argv.extend(["--mode", args.mode])

        engine_main(engine_argv, project_root=project_root)
        return

    if args.cmd == "curve-backtest":
        from curves.backtest.backtestor import Backtestor
        force_serial = (
            sys.platform.startswith("win")
            and args.processes > 1
            and os.environ.get("FI_DISABLE_WINDOWS_CURVE_MP", "0") == "1"
        )
        if force_serial:
            logger.warning(
                "Curve backtest multiprocessing was disabled explicitly on Windows; "
                "falling back to serial execution because FI_DISABLE_WINDOWS_CURVE_MP=1."
            )
        for btype in expand_backfill_btypes(args.btype):
            logger.info(f"Running curve backfill for {btype}...")
            try:
                bt = Backtestor(
                    btype=btype,
                    start=args.start,
                    end=args.end,
                    update_list=args.update_list or ["pool"],
                    processes=args.processes,
                    serial=force_serial,
                )
                bt.run()
            except Exception as exc:
                logger.exception(f"Curve backfill failed for {btype}: {exc}")
                logger.warning(f"Continuing with the next requested backfill type after {btype} failure.")
        return

    if args.cmd == "futures-analytics-backfill":
        import datetime as _dt
        from dateutil.relativedelta import relativedelta as _rd
        from curves.utils.retrieve import retrieveFuturesDatabaseTS
        from curves.generators.futures_analytics import FuturesAnalyticsGenerator
        # fa_start / fa_end arrive as 'YYYY-MM-DD' strings (or None).
        end_date = _dt.datetime.strptime(args.fa_end, "%Y-%m-%cd ../d").date() if args.fa_end else _dt.date.today()
        start_date = _dt.datetime.strptime(args.fa_start, "%Y-%m-%d").date() if args.fa_start else (end_date - _rd(years=2))
        # Step 1: refresh DIR_DATA/futures-db.pkl with the full Wind analytics
        # history (irr / fytm / ctd / contract closes) over the requested window.
        prange = [start_date, end_date]
        logger.info(
            f"futures-analytics-backfill: fetching futures-db.pkl {start_date} → {end_date}..."
        )
        try:
            retrieveFuturesDatabaseTS(prange, on_demand=True)
        except Exception as exc:
            logger.warning(f"futures-analytics-backfill: Wind retrieval failed ({exc}), "
                           "rebuilding from existing futures-db.pkl")
        # Step 2: reshape futures-db.pkl into futures-analytics.pkl
        start_str = args.fa_start.replace("-", "") if args.fa_start else None
        end_str = args.fa_end.replace("-", "") if args.fa_end else None
        rewrite = getattr(args, "rewrite", False)
        logger.info(
            f"futures-analytics-backfill: reshape start={start_str or 'all'}, "
            f"end={end_str or 'today'}, rewrite={rewrite}"
        )
        gen = FuturesAnalyticsGenerator(asof=end_str, start=start_str)
        gen.run(rewrite=rewrite)
        logger.info("futures-analytics-backfill: done.")
        return

    if args.cmd == "futures-stats-update":
        import datetime as _dt
        from curves.generators.stat import StatGenerator
        # fs_asof arrives as 'YYYY-MM-DD' string (or None).
        asof = _dt.datetime.strptime(args.fs_asof, "%Y-%m-%d").date() if args.fs_asof else _dt.date.today()
        logger.info(f"futures-stats-update: computing futures spreads for {asof}...")
        try:
            gen = StatGenerator(asof=asof)
            gen.compute_futures_stats()
            logger.info("futures-stats-update: done.")
        except Exception as exc:
            logger.error(f"futures-stats-update: failed ({exc})")
            raise
        return

    raise ValueError(f"Unknown command: {args.cmd}")


if __name__ == "__main__":
    # Configure logging and show live log window only in the main process
    try:
        from utils.log_window import setup_logging, get_logger
        mp.freeze_support()
        # Ensure only the main process creates the GUI log window
        setup_logging(show_window=_should_show_log_window(sys.argv[1:]))
        logger = get_logger(__name__)
    except Exception:
        # Fallback: continue without GUI logging
        logger = logging.getLogger(__name__)
    main()
