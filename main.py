import threading

import rumps
from AppKit import NSApplication, NSMenu, NSMenuItem
from PyObjCTools import AppHelper

import api_errors
import app_safety
import config
import history
import hotkey
import live_transcribe
import main_window
import mic_lock
import output
import recording_window
import sounds
from audio_recorder import AudioRecorder
from resources import resource_path
from transcriber import get_transcriber

MIC_OWNER = "dictation"

STATE_IDLE = ""
STATE_RECORDING = " 🔴"
STATE_BUSY = " …"

APP_ICON = resource_path("logos/lite-whisper-no-bg-colored.png")


def _install_edit_menu():
    """Cmd+C/Cmd+X/Cmd+V/Cmd+A (and a text field's right-click Cut/Copy/
    Paste) route through AppKit's key-equivalent/validation system, which
    matches against menu items in NSApp.mainMenu — it isn't wired directly
    into NSTextView's own key handling. rumps (an LSUIElement/accessory
    app, so this never shows as a visible menu bar) never sets a main menu
    at all, so every text field in every one of this app's own windows
    (chat input, the API key field in Settings, ...) had no Cut/Copy/Paste/
    Select All to route to — from the user's side that looks exactly like
    "copy and paste don't work here." The fix doesn't need to be visible:
    setting NSApp.mainMenu with standard actions (target nil, so each
    routes to whatever the first responder is) is enough on its own.
    """
    # Deliberately no App/Quit menu item here: rumps already owns Quit
    # (wired to its own quit_application, which stops the hotkey listener
    # first) — a Cmd+Q bound to NSApplication's plain terminate: would
    # bypass that cleanup.
    main_menu = NSMenu.alloc().init()

    edit_menu_item = NSMenuItem.alloc().init()
    main_menu.addItem_(edit_menu_item)
    edit_menu = NSMenu.alloc().initWithTitle_("Edit")
    edit_menu_item.setSubmenu_(edit_menu)

    for title, selector, key in [
        ("Cut", "cut:", "x"),
        ("Copy", "copy:", "c"),
        ("Paste", "paste:", "v"),
        ("Select All", "selectAll:", "a"),
    ]:
        edit_menu.addItem_(
            NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, selector, key)
        )

    # NSApp (the PyObjC global proxy) is only live once the shared
    # NSApplication instance exists — rumps.App.__init__ doesn't create it
    # synchronously, so referencing NSApp here (rather than fetching the
    # instance explicitly) crashed the packaged app on launch with
    # AttributeError: 'NoneType' object has no attribute 'setMainMenu_'.
    NSApplication.sharedApplication().setMainMenu_(main_menu)


class LiteWhisperApp(rumps.App):
    def __init__(self):
        app_safety.install_crash_guards()
        app_safety.configure_tls_ca()
        app_safety.disable_app_nap()

        super().__init__(
            "lite-whisper", title=STATE_IDLE, icon=APP_ICON, template=True, quit_button=None
        )
        _install_edit_menu()
        self.record_item = rumps.MenuItem("Start Recording", callback=self.on_toggle)
        self.menu = [
            self.record_item,
            "Open LiteWhisper",
            "Transcribe File",
            "History",
            "Permissions",
            "Settings",
            None,
            "Quit",
        ]
        self.recorder = AudioRecorder()
        self.live_dictation = live_transcribe.LiveDictation()
        # Guards start/stop transitions so rapid hotkey + menu clicks or a
        # slow Bluetooth HFP open can never start and stop concurrently.
        self._toggle_lock = threading.Lock()
        self._starting_recording = False
        self._starting_live = False
        # Set while the "Stop recording?" question is on screen, so a second
        # Escape answers "No" instead of asking again.
        self._stop_prompt_active = threading.Event()
        recording_window.configure(
            stop_callback=self.on_toggle,
            level_source=lambda: (
                self.live_dictation.level
                if self.live_dictation.is_active
                else self.recorder.level
            ),
            live_stop_callback=self.on_live_toggle,
        )
        self._overlay_state("idle")
        self._listener = hotkey.start_listener(
            self.on_toggle,
            on_live_toggle=self.on_live_toggle,
            on_cancel=self.on_cancel,
            is_active=lambda: self.recorder.is_recording or self.live_dictation.is_active,
        )
        rumps.events.on_wake.register(self._on_system_wake)

    def _on_system_wake(self):
        # macOS can disable or invalidate event taps across sleep/wake.
        try:
            self._listener.ensure_enabled()
        except Exception:
            app_safety.get_logger().exception("Failed to refresh hotkey listener on wake")

    @rumps.clicked("Open LiteWhisper")
    def open_main_window(self, _):
        self._show_window("home")

    @rumps.clicked("Transcribe File")
    def open_transcribe_file(self, _):
        self._show_window("transcribe")

    @rumps.clicked("History")
    def show_history(self, _):
        self._show_window("history")

    @rumps.clicked("Permissions")
    def show_permissions(self, _):
        self._show_window("permissions")

    @rumps.clicked("Settings")
    def show_settings(self, _):
        self._show_window("config")

    def _show_window(self, page):
        try:
            main_window.show(page=page)
        except Exception as e:
            app_safety.notify("lite-whisper", "Could not open window", str(e))

    @rumps.clicked("Quit")
    def quit_app(self, _):
        self._listener.stop()
        app_safety.end_app_nap_activity()
        rumps.quit_application()

    def _set_status(self, title, item_title=None):
        """Update the menu-bar title from any thread.

        rumps writes straight through to NSStatusItem, and touching AppKit
        off the main thread can abort inside NSStatusItem's own layout pass
        (`NSViewHierarchyInvalidateVisibleRect` assertion, seen in a real
        crash report). Transcription workers and the hotkey thread all reach
        this method, so the write is always queued on the main thread.
        """

        def apply():
            self.title = title
            if item_title is not None:
                self.record_item.title = item_title

        AppHelper.callAfter(apply)

    def _overlay_state(self, state):
        """Drive the overlay from any thread.

        The hotkey tap and the transcription worker both call this, and
        AppKit only tolerates window changes on the main thread.
        """
        AppHelper.callAfter(recording_window.set_state, state)

    def on_toggle(self, sender=None):
        with self._toggle_lock:
            if self._starting_recording:
                return
            if self.recorder.is_recording:
                self._hide_stop_prompt()
                sounds.play_stop()
                self._set_status(STATE_BUSY, "Start Recording")
                self._overlay_state("processing")
                # Even when this is triggered by the overlay's stop button (main
                # thread), the PortAudio teardown must not run there: a wedged
                # audio driver would freeze the whole app.
                threading.Thread(
                    target=self._stop_recording, name="dictation-stop", daemon=True
                ).start()
                return

            if self.live_dictation.is_active or self._starting_live:
                app_safety.notify("lite-whisper", "", "Microphone is busy")
                return
            if not mic_lock.acquire(MIC_OWNER):
                app_safety.notify("lite-whisper", "", "Microphone is busy")
                return
            self._starting_recording = True

        # Opening a CoreAudio/PortAudio stream (especially Bluetooth HFP or
        # virtual mics) can block for >1s, so never run it on the main thread
        # (which is where menu-bar clicks arrive).
        threading.Thread(
            target=self._start_recording, name="dictation-start", daemon=True
        ).start()

    def _start_recording(self):
        try:
            self.recorder.start()
        except Exception as e:
            # Without this the exception vanished into the worker thread:
            # the icon stayed idle, nothing was recorded, and the mic lock
            # stayed held so every later attempt reported "busy".
            mic_lock.release(MIC_OWNER)
            app_safety.notify("lite-whisper", "Could not record", str(e))
            return
        finally:
            with self._toggle_lock:
                self._starting_recording = False

        sounds.play_start()
        self._set_status(STATE_RECORDING, "Stop Recording")
        self._overlay_state("recording")

    def on_live_toggle(self, sender=None):
        with self._toggle_lock:
            if self._starting_live:
                return
            if self.live_dictation.is_active:
                self._hide_stop_prompt()
                # The overlay goes idle immediately; the teardown (which may wait
                # on a slow transcription of the last utterance) happens on a
                # worker so the UI never looks stuck.
                self._overlay_state("idle")
                threading.Thread(
                    target=self._stop_live, name="live-stop", daemon=True
                ).start()
                return
            if self.recorder.is_recording or self._starting_recording:
                app_safety.notify("lite-whisper", "", "Microphone is busy")
                return
            self._starting_live = True

        threading.Thread(
            target=self._start_live, name="live-start", daemon=True
        ).start()

    def _start_live(self):
        try:
            started = self.live_dictation.start()
        except Exception as e:
            app_safety.notify("lite-whisper", "Live dictation", api_errors.describe(e))
            return
        finally:
            with self._toggle_lock:
                self._starting_live = False

        if not started:
            app_safety.notify("lite-whisper", "", "Microphone is busy or unavailable")
            return
        sounds.play_start()
        self._overlay_state("live")

    def on_cancel(self, sender=None):
        """Escape during a recording: ask before dropping it.

        The hotkey tap calls this from its own thread, so every AppKit call
        is handed to the main thread. A second Escape while the question is
        up answers "No" and leaves the recording running.
        """
        if self._stop_prompt_active.is_set():
            self._stop_prompt_active.clear()
            AppHelper.callAfter(recording_window.dismiss_stop_prompt)
            return
        if not (self.recorder.is_recording or self.live_dictation.is_active):
            return
        self._stop_prompt_active.set()
        AppHelper.callAfter(self._show_stop_prompt)

    def _show_stop_prompt(self):
        # The flag may have been cleared by a second Escape or by a stop
        # request while this was queued on the main thread.
        if not self._stop_prompt_active.is_set():
            return
        recording_window.prompt_stop(
            self._cancel_recording, self._stop_prompt_closed
        )

    def _stop_prompt_closed(self):
        self._stop_prompt_active.clear()

    def _hide_stop_prompt(self):
        if self._stop_prompt_active.is_set():
            self._stop_prompt_active.clear()
            AppHelper.callAfter(recording_window.dismiss_stop_prompt)

    def _cancel_recording(self):
        """Yes in the stop prompt: drop the recording without transcribing.

        The button click arrives on the main thread, so the audio teardown is
        handed to a worker — same reason as _stop_recording().
        """
        self._stop_prompt_active.clear()
        threading.Thread(
            target=self._cancel_audio, name="dictation-cancel", daemon=True
        ).start()

    def _stop_live(self):
        try:
            self.live_dictation.stop()
        except Exception as e:
            app_safety.notify("lite-whisper", "Live dictation", api_errors.describe(e))
            self._overlay_state("idle")

    def _stop_recording(self):
        try:
            wav_bytes = self.recorder.stop()
        except Exception as e:
            mic_lock.release(MIC_OWNER)
            AppHelper.callAfter(self._stop_failed, str(e))
            return
        mic_lock.release(MIC_OWNER)
        self._transcribe(wav_bytes)

    def _stop_failed(self, message):
        self._set_status(STATE_IDLE, "Start Recording")
        self._overlay_state("idle")
        app_safety.notify("lite-whisper", "Could not stop recording", message)

    def _cancel_audio(self):
        try:
            if self.live_dictation.is_active:
                self.live_dictation.cancel()
                sounds.play_stop()
                return
            if not self.recorder.is_recording:
                return
            self.recorder.cancel()
            sounds.play_stop()
        except Exception as e:
            app_safety.notify(
                "lite-whisper", "Could not cancel recording", api_errors.describe(e)
            )
        finally:
            # Always drop the lock: a failed teardown must not leave the app
            # reporting "Microphone is busy" until it is restarted.
            mic_lock.release(MIC_OWNER)
            AppHelper.callAfter(self._reset_after_cancel)

    def _reset_after_cancel(self):
        self._set_status(STATE_IDLE, "Start Recording")
        self._overlay_state("idle")

    def _transcribe(self, wav_bytes):
        try:
            if not wav_bytes:
                raise ValueError("Recording is empty")

            if not self.recorder.last_had_speech:
                app_safety.notify("lite-whisper", "", "No speech detected")
                return

            cfg = config.load()
            transcriber = get_transcriber(
                engine=cfg["engine"],
                model=cfg["model"],
                local_model_size=cfg["local_model_size"],
                api_key=cfg["openrouter_api_key"],
            )
            text = transcriber.transcribe(wav_bytes)

            if text.strip():
                usage = getattr(transcriber, "last_usage", None)
                if cfg["engine"] == "local":
                    model_label = f"Local · {cfg['local_model_size']}"
                else:
                    model_label = f"Cloud · {cfg['model']}"
                history.append(text, usage=usage, model=model_label)
                output.deliver(text)
            else:
                app_safety.notify("lite-whisper", "", "No speech detected")
        except Exception as e:
            app_safety.notify(
                "lite-whisper", "Transcription failed", api_errors.describe(e)
            )
        finally:
            self._set_status(STATE_IDLE, "Start Recording")
            self._overlay_state("idle")


if __name__ == "__main__":
    LiteWhisperApp().run()
