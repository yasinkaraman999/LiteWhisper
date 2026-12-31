"""Short UI feedback sounds played natively via AppKit's NSSound.

Uses NSSound on the main thread instead of spawning `afplay` subprocesses:
spawning child processes on every recording start/stop leaves unreaped
processes and invokes posix_spawn/CoreAudio concurrently with PortAudio
stream teardown.
"""

from AppKit import NSSound

import app_safety

START_SOUND = "/System/Library/Sounds/Tink.aiff"
# Pop.aiff has an audible two-part "pop-pop" envelope (~1.6s), which reads
# as a double beep. Bottle.aiff is a short, single, clean hit instead.
STOP_SOUND = "/System/Library/Sounds/Bottle.aiff"

_cache = {}


def _play_on_main(path):
    try:
        sound = _cache.get(path)
        if sound is None:
            sound = NSSound.alloc().initWithContentsOfFile_byReference_(path, True)
            if sound is None:
                return
            _cache[path] = sound
        if sound.isPlaying():
            sound.stop()
        sound.play()
    except Exception:
        app_safety.get_logger().exception("Failed to play sound %s", path)


def _play(path):
    app_safety.run_on_main(_play_on_main, path)


def play_start():
    _play(START_SOUND)


def play_stop():
    _play(STOP_SOUND)
