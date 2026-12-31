"""Process-wide stability guards for the packaged macOS menu-bar app.

Addresses three failure modes seen in long-running py2app builds:

1. TLS CA bundle vanishing (`/var/folders/.../T/...`):
   When `certifi` is zipped inside `python3XX.zip`, `certifi.where()` extracts
   `cacert.pem` to a temp directory via `importlib.resources.as_file()` and
   caches that path forever. macOS periodically cleans `/var/folders/.../T/`,
   and concurrent first-call threads can also race and delete each other's temp
   file. `setup.py` unpacks `certifi` directly, and `configure_tls_ca()` backs
   that up at runtime by ensuring a permanent on-disk CA path exists before any
   worker thread makes an HTTPS call.

2. Hidden modal freezes and silent exits (`AppHelper.runEventLoop`):
   By default, PyObjC's `runEventLoop()` handles any uncaught main-thread
   Python exception by popping up deprecated `NSRunAlertPanel`. In an
   `LSUIElement` accessory app that panel can block the main loop behind other
   windows (freezing the app) or dismiss and call `sys.exit(0)` with no crash
   report. Overriding it logs the traceback to `~/.config/lite-whisper/app.log`
   and keeps the event loop alive.

3. Off-main-thread `rumps.notification` calls and App Nap throttling:
   `notify()` always dispatches `rumps.notification` onto the main thread, and
   `disable_app_nap()` prevents macOS from throttling the background process
   and causing `CGEventTap` timeouts, while still allowing normal Mac sleep.
"""

import faulthandler
import logging
import os
import sys
import tempfile
import threading
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from Foundation import (
    NSActivityUserInitiatedAllowingIdleSystemSleep,
    NSProcessInfo,
    NSThread,
)
from PyObjCTools import AppHelper

import config

LOG_PATH = config.CONFIG_DIR / "app.log"
CRASH_LOG_PATH = config.CONFIG_DIR / "crash.log"
FALLBACK_CACERT_PATH = config.CONFIG_DIR / "cacert.pem"

_logger = None
_fault_stream = None
_activity_token = None
_installed = False


def get_logger():
    global _logger
    if _logger is not None:
        return _logger
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("litewhisper")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(
            LOG_PATH, maxBytes=512 * 1024, backupCount=2, encoding="utf-8"
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(threadName)s: %(message)s")
        )
        logger.addHandler(handler)
    _logger = logger
    return logger


def _is_temp_path(path_str):
    try:
        resolved = str(Path(path_str).resolve())
    except OSError:
        resolved = str(path_str)
    temp_root = str(Path(tempfile.gettempdir()).resolve())
    return (
        resolved.startswith(temp_root + os.sep)
        or "/var/folders/" in resolved
        or resolved.startswith("/tmp/")
    )


def configure_tls_ca():
    """Ensure `certifi` / `requests` always resolve to a permanent CA bundle.

    Called once on the main thread at startup before any background thread
    makes an HTTPS request. When `certifi` is unpacked in the `.app` bundle
    (via `setup.py`'s `packages`), `certifi.where()` already points to a
    permanent file inside the bundle. If it ever points to a transient temp
    path or a missing file, materialize a permanent copy under
    `~/.config/lite-whisper/cacert.pem` and point both `certifi` and `requests`
    at it.
    """
    try:
        import certifi
    except Exception:
        return None

    ca_path = None
    try:
        candidate = certifi.where()
        if candidate and os.path.isfile(candidate) and not _is_temp_path(candidate):
            ca_path = candidate
    except Exception:
        ca_path = None

    if ca_path is None:
        try:
            config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            pem = certifi.contents()
            tmp = FALLBACK_CACERT_PATH.with_suffix(".pem.tmp")
            tmp.write_text(pem, encoding="ascii")
            os.replace(tmp, FALLBACK_CACERT_PATH)
            ca_path = str(FALLBACK_CACERT_PATH)
            certifi.where = lambda _p=ca_path: _p
            if hasattr(certifi, "core"):
                certifi.core.where = lambda _p=ca_path: _p
        except Exception:
            get_logger().exception("Failed to materialize fallback TLS CA bundle")
            return None

    os.environ["REQUESTS_CA_BUNDLE"] = ca_path
    os.environ["SSL_CERT_FILE"] = ca_path
    try:
        import requests.certs

        requests.certs.where = lambda _p=ca_path: _p
    except Exception:
        pass
    return ca_path


def _unexpected_error_handler():
    """Replacement for `AppHelper.unexpectedErrorAlertPanel`.

    Logs the traceback and returns True so the event loop keeps running
    instead of stalling on a hidden modal alert or silently calling
    `sys.exit(0)`.
    """
    exc_info = sys.exc_info()
    get_logger().error(
        "Uncaught exception on main event loop:\n%s",
        "".join(traceback.format_exception(*exc_info)),
    )
    return True


def _sys_excepthook(exc_type, exc_value, exc_tb):
    get_logger().error(
        "Uncaught exception:\n%s",
        "".join(traceback.format_exception(exc_type, exc_value, exc_tb)),
    )


def _threading_excepthook(args):
    get_logger().error(
        "Uncaught exception in thread %s:\n%s",
        getattr(args.thread, "name", "?"),
        "".join(
            traceback.format_exception(
                args.exc_type, args.exc_value, args.exc_traceback
            )
        ),
    )


def install_crash_guards():
    """Install log-and-continue hooks and native fault dumping."""
    global _fault_stream, _installed
    if _installed:
        return
    _installed = True

    logger = get_logger()
    try:
        # Cap crash.log size on startup so repeated faults never fill disk.
        if CRASH_LOG_PATH.exists() and CRASH_LOG_PATH.stat().st_size > 256 * 1024:
            CRASH_LOG_PATH.write_text("", encoding="utf-8")
        _fault_stream = open(CRASH_LOG_PATH, "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_fault_stream, all_threads=True)
    except Exception:
        logger.exception("Failed to enable faulthandler")

    AppHelper.unexpectedErrorAlertPanel = _unexpected_error_handler
    sys.excepthook = _sys_excepthook
    threading.excepthook = _threading_excepthook


def disable_app_nap():
    """Prevent macOS App Nap from throttling the menu-bar process.

    Allows normal display/system sleep (`AllowingIdleSystemSleep`), while
    keeping event-tap and audio responsiveness intact when no window is open.
    """
    global _activity_token
    if _activity_token is not None:
        return
    try:
        _activity_token = NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
            NSActivityUserInitiatedAllowingIdleSystemSleep,
            "Global dictation hotkey and audio capture",
        )
    except Exception:
        get_logger().exception("Failed to begin App Nap exemption activity")


def end_app_nap_activity():
    global _activity_token
    if _activity_token is None:
        return
    try:
        NSProcessInfo.processInfo().endActivity_(_activity_token)
    except Exception:
        pass
    _activity_token = None


def run_on_main(func, *args, **kwargs):
    """Run `func(*args, **kwargs)` on the main thread."""
    if NSThread.isMainThread():
        func(*args, **kwargs)
    else:
        AppHelper.callAfter(func, *args, **kwargs)


def notify(title, subtitle="", message=""):
    """Thread-safe wrapper around `rumps.notification`.

    `rumps.notification` calls AppKit/Foundation `NSUserNotificationCenter`
    directly, which is unsafe off the main thread. Always marshal it to the
    main thread and swallow notification errors so a UI notification failure
    never kills a background worker.
    """
    import rumps

    title_s = "" if title is None else str(title)
    subtitle_s = "" if subtitle is None else str(subtitle)
    message_s = "" if message is None else str(message)

    def _deliver():
        try:
            rumps.notification(title_s, subtitle_s, message_s)
        except Exception:
            get_logger().exception("Failed to deliver notification")

    run_on_main(_deliver)
