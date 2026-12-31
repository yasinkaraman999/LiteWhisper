import threading
import time

from AppKit import NSPasteboard, NSPasteboardTypeString
from Foundation import NSThread
from PyObjCTools import AppHelper
from pynput.keyboard import Controller, Key

_kb = Controller()


def _write_pasteboard(text):
    # NSPasteboard is used directly (instead of shelling out to pbcopy)
    # because pbcopy relies on the LANG env var to decide the text encoding,
    # which GUI-launched .app bundles don't inherit — that silently mangles
    # non-ASCII characters (e.g. Turkish ş/ü/ı) into mojibake.
    pasteboard = NSPasteboard.generalPasteboard()
    pasteboard.clearContents()
    pasteboard.setString_forType_(text, NSPasteboardTypeString)


def copy(text):
    """Puts text on the clipboard, always touching NSPasteboard on the main thread."""
    if NSThread.isMainThread():
        _write_pasteboard(text)
        return

    done = threading.Event()
    error = [None]

    def apply():
        try:
            _write_pasteboard(text)
        except Exception as e:
            error[0] = e
        finally:
            done.set()

    AppHelper.callAfter(apply)
    done.wait(timeout=2.0)
    if error[0] is not None:
        raise error[0]


def deliver(text):
    """Copies text to the clipboard and pastes it into the focused app."""
    copy(text)

    # Give the target app a moment to regain focus after any UI interaction.
    time.sleep(0.1)
    with _kb.pressed(Key.cmd):
        _kb.press("v")
        _kb.release("v")
