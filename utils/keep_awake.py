# -*- coding: utf-8 -*-
"""Keep the computer from idle-sleeping while the web console runs, so the live monitor, Wind and the tunnel
(phone app at /m) keep working when nobody touches the machine. The display may still turn off.

macOS: a `caffeinate -i -w <pid>` child, which ends by itself when this process exits.
Windows: SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED) for this process.
Set FI_KEEP_AWAKE=0 to turn it off."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys

logger = logging.getLogger(__name__)

_proc = None


def keep_awake() -> bool:
    """Start preventing idle system sleep for the life of this process. Returns True when active."""
    global _proc
    if os.environ.get("FI_KEEP_AWAKE", "1").strip().lower() in {"0", "false", "no", "off"}:
        logger.info("Keep-awake off (FI_KEEP_AWAKE=0): the computer may sleep and stop the console.")
        return False
    try:
        if sys.platform == "darwin":
            if _proc is not None and _proc.poll() is None:
                return True
            exe = shutil.which("caffeinate") or "/usr/bin/caffeinate"
            _proc = subprocess.Popen([exe, "-i", "-w", str(os.getpid())],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            logger.info("Keep-awake on: this Mac will not idle-sleep while the console runs (display may sleep).")
            return True
        if sys.platform == "win32":
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
            ok = ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            if ok:
                logger.info("Keep-awake on: Windows will not idle-sleep while the console runs.")
            return bool(ok)
    except Exception:
        logger.exception("Keep-awake could not start; the computer may sleep and stop the console.")
    return False
