"""Global hotkey listener built directly on Quartz CGEventTap.

Replaces `pynput.keyboard.Listener` because pynput on macOS:
  1. Calls `TISCopyCurrentKeyboardInputSource()` on its background thread
     (triggers HIToolbox main-queue assertion crashes on modern macOS).
  2. Listens to `NSSystemDefined` (volume/brightness/media keys) and calls
     `NSEvent.eventWithCGEvent_()` off the main thread.
  3. Never handles `kCGEventTapDisabledByTimeout` or
     `kCGEventTapDisabledByUserInput`, so any brief CPU spike, App Nap
     throttle, or sleep/wake permanently kills hotkeys until app restart.

This tap listens only to `kCGEventKeyDown` and `kCGEventKeyUp`, touches zero
AppKit/HIToolbox APIs on the tap thread, immediately returns for unrelated
keys, and re-enables itself automatically whenever macOS disables the tap or
the Mac wakes from sleep.
"""

import threading
import time

from Quartz import (
    CFMachPortCreateRunLoopSource,
    CFMachPortInvalidate,
    CFRunLoopAddSource,
    CFRunLoopGetCurrent,
    CFRunLoopRemoveSource,
    CFRunLoopRun,
    CFRunLoopStop,
    CGEventGetFlags,
    CGEventGetIntegerValueField,
    CGEventMaskBit,
    CGEventTapCreate,
    CGEventTapEnable,
    CGEventTapIsEnabled,
    CGRequestListenEventAccess,
    kCFRunLoopDefaultMode,
    kCGEventFlagMaskAlternate,
    kCGEventFlagMaskCommand,
    kCGEventFlagMaskControl,
    kCGEventFlagMaskShift,
    kCGEventKeyDown,
    kCGEventKeyUp,
    kCGEventTapDisabledByTimeout,
    kCGEventTapDisabledByUserInput,
    kCGEventTapOptionDefault,
    kCGHeadInsertEventTap,
    kCGKeyboardEventAutorepeat,
    kCGKeyboardEventKeycode,
    kCGSessionEventTap,
)

import app_safety

SPACE_KEYCODE = 49  # kVK_Space
ESCAPE_KEYCODE = 53  # kVK_Escape
DEBOUNCE_SECONDS = 0.4

_KEY_EVENT_MASK = CGEventMaskBit(kCGEventKeyDown) | CGEventMaskBit(kCGEventKeyUp)
_DISALLOWED_MODIFIERS = kCGEventFlagMaskCommand | kCGEventFlagMaskControl


class HotkeyListener:
    def __init__(self, on_toggle, on_live_toggle=None, on_cancel=None, is_active=None):
        self._on_toggle = on_toggle
        self._on_live_toggle = on_live_toggle
        self._on_cancel = on_cancel
        self._is_active = is_active

        self._lock = threading.Lock()
        self._stopped = False
        self._tap = None
        self._source = None
        self._loop = None
        self._thread = None
        self._last_triggered = 0.0
        self._last_live_triggered = 0.0
        # Keep a strong reference to the C-callback Python callable for the
        # lifetime of the tap so it can never be garbage-collected.
        self._callback = self._handle_event

    def start(self):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopped = False
            self._thread = threading.Thread(
                target=self._run, name="hotkey-tap", daemon=True
            )
            self._thread.start()

    def stop(self):
        with self._lock:
            self._stopped = True
            tap, self._tap = self._tap, None
            source, self._source = self._source, None
            loop, self._loop = self._loop, None

        try:
            if tap is not None:
                CGEventTapEnable(tap, False)
                CFMachPortInvalidate(tap)
            if loop is not None:
                if source is not None:
                    CFRunLoopRemoveSource(loop, source, kCFRunLoopDefaultMode)
                CFRunLoopStop(loop)
        except Exception:
            app_safety.get_logger().exception("Error while stopping hotkey event tap")

    def ensure_enabled(self):
        """Re-enable the event tap (e.g. after Mac sleep/wake), or recreate it
        if the mach port was invalidated or permissions were granted late."""
        with self._lock:
            if self._stopped:
                return
            tap = self._tap
            alive = self._thread is not None and self._thread.is_alive()

        if tap is not None and alive:
            try:
                if not CGEventTapIsEnabled(tap):
                    CGEventTapEnable(tap, True)
                    app_safety.get_logger().info("Re-enabled hotkey event tap")
                return
            except Exception:
                app_safety.get_logger().exception("Failed to re-enable hotkey event tap")

        # Tap is gone or thread died (e.g. permissions granted after launch,
        # or mach port invalidated across sleep) — restart cleanly.
        self.stop()
        self.start()

    def _run(self):
        tap = None
        source = None
        loop = None
        try:
            tap = CGEventTapCreate(
                kCGSessionEventTap,
                kCGHeadInsertEventTap,
                kCGEventTapOptionDefault,
                _KEY_EVENT_MASK,
                self._callback,
                None,
            )
            if tap is None:
                app_safety.get_logger().warning(
                    "CGEventTapCreate returned None (missing Accessibility or Input Monitoring permission)"
                )
                return

            source = CFMachPortCreateRunLoopSource(None, tap, 0)
            loop = CFRunLoopGetCurrent()
            with self._lock:
                if self._stopped:
                    CFMachPortInvalidate(tap)
                    return
                self._tap = tap
                self._source = source
                self._loop = loop

            CFRunLoopAddSource(loop, source, kCFRunLoopDefaultMode)
            CGEventTapEnable(tap, True)
            CFRunLoopRun()
        except Exception:
            app_safety.get_logger().exception("Hotkey event tap thread crashed")
        finally:
            with self._lock:
                if self._tap is tap:
                    self._tap = None
                if self._source is source:
                    self._source = None
                if self._loop is loop:
                    self._loop = None
            try:
                if tap is not None:
                    CGEventTapEnable(tap, False)
                    CFMachPortInvalidate(tap)
            except Exception:
                pass

    def _handle_event(self, _proxy, event_type, event, _refcon):
        try:
            if event_type in (
                kCGEventTapDisabledByTimeout,
                kCGEventTapDisabledByUserInput,
            ):
                tap = self._tap
                if tap is not None and not self._stopped:
                    CGEventTapEnable(tap, True)
                    app_safety.get_logger().warning(
                        "Hotkey event tap was disabled by macOS (%s); re-enabled",
                        hex(event_type),
                    )
                return event

            if event_type not in (kCGEventKeyDown, kCGEventKeyUp):
                return event

            keycode = CGEventGetIntegerValueField(event, kCGKeyboardEventKeycode)
            if keycode != SPACE_KEYCODE and keycode != ESCAPE_KEYCODE:
                return event

            if keycode == ESCAPE_KEYCODE:
                active = self._is_active() if self._is_active is not None else False
                if not active or self._on_cancel is None:
                    return event
                # Ignore autorepeat: holding Escape must not answer the stop
                # question and then immediately re-open it.
                is_autorepeat = bool(
                    CGEventGetIntegerValueField(event, kCGKeyboardEventAutorepeat)
                )
                if event_type == kCGEventKeyDown and not is_autorepeat:
                    threading.Thread(
                        target=self._on_cancel, name="hotkey-cancel", daemon=True
                    ).start()
                return None

            flags = CGEventGetFlags(event)
            is_option_space = bool(flags & kCGEventFlagMaskAlternate) and not (
                flags & _DISALLOWED_MODIFIERS
            )
            if not is_option_space:
                return event

            is_shift = bool(flags & kCGEventFlagMaskShift)
            is_autorepeat = bool(
                CGEventGetIntegerValueField(event, kCGKeyboardEventAutorepeat)
            )

            if event_type == kCGEventKeyDown and not is_autorepeat:
                now = time.monotonic()
                # Holding the combo a beat too long can still deliver two
                # separate key-down events (not flagged as autorepeat) for
                # what the user experiences as a single press. Debounce on
                # top of the autorepeat check so the callback only fires once.
                if is_shift:
                    if (
                        self._on_live_toggle is not None
                        and now - self._last_live_triggered > DEBOUNCE_SECONDS
                    ):
                        self._last_live_triggered = now
                        # Hand off immediately so the event tap never stalls.
                        threading.Thread(
                            target=self._on_live_toggle,
                            name="hotkey-live",
                            daemon=True,
                        ).start()
                elif now - self._last_triggered > DEBOUNCE_SECONDS:
                    self._last_triggered = now
                    threading.Thread(
                        target=self._on_toggle, name="hotkey-toggle", daemon=True
                    ).start()

            # Suppress both key-down and key-up for the combo (including
            # autorepeat) so nothing leaks through to the focused app.
            return None
        except Exception:
            app_safety.get_logger().exception("Unhandled error in hotkey event tap")
            return event


def start_listener(on_toggle, on_live_toggle=None, on_cancel=None, is_active=None):
    """Runs a global hotkey listener in a background thread.

    Option+Space toggles batch recording; Shift+Option+Space toggles live
    dictation. Both key combos are consumed at the OS event-tap level so
    neither ever reaches the frontmost app as literal characters.

    Escape cancels an in-progress recording (batch or live) and is swallowed
    only while one is active — the rest of the time it passes straight through.

    Returns the listener so the caller can stop() or ensure_enabled() it.
    """
    # CGPreflightListenEventAccess() alone never triggers the native
    # permission dialog. This actively requests Input Monitoring access,
    # which is what makes the system prompt (and the Settings entry) appear.
    CGRequestListenEventAccess()

    listener = HotkeyListener(
        on_toggle,
        on_live_toggle=on_live_toggle,
        on_cancel=on_cancel,
        is_active=is_active,
    )
    listener.start()
    return listener
