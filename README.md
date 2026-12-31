# LiteWhisper

A native macOS speech-to-text app that lives in the menu bar. Press
**Option + Space** to start recording, press it again to stop; the text is
copied to the clipboard and pasted straight into whatever app has focus.
**Esc** asks to cancel a recording in progress.

Transcription runs through one of two engines:

- **Cloud** — OpenRouter, using your own API key. Cost and duration are recorded
  per transcription.
- **Local** — faster-whisper, fully offline. No audio leaves the machine.

Built with PyObjC against AppKit for macOS 26 (Tahoe): a real
`NSSplitViewController` sidebar with Liquid Glass material, GPU-animated Aurora
accents, source-list navigation, and grouped settings rows.

## The recording overlay

While you speak, a floating Liquid Glass panel shows a flowing Aurora waveform
with a GPU-rotated gradient rim glow. It never takes focus, so it cannot
interrupt whatever you are typing into, and it floats above full-screen apps.

Once you stop, the bars give way to intertwined Aurora ribbons while the
transcription is in flight, so the wait reads as work in progress rather than a
freeze. Three styles are available: **Classic**, **Mini**, and **Hidden**.

The panel can be dragged anywhere and snaps to the nearest of twenty dock
positions — five along each edge of the screen.

## Features

- Native Quartz `CGEventTap` global hotkey with automatic self-healing on
  timeout and wake from sleep
- Floating Liquid Glass recording overlay with animated Aurora rim glow,
  gradient waveform, processing ribbons, three display styles, and twenty dock
  positions
- Audio cleanup before every transcription: high-pass filter, spectral noise
  reduction with an adjustable strength, VAD silence skipping/trimming, and peak
  normalisation
- Drag-and-drop **Transcribe File** page supporting WAV, MP3, M4A, AIFF, OPUS,
  OGG, MP4, and CAF files of any length
- Searchable settings window modelled on System Settings, with an Aurora Home
  dashboard and live metrics
- Searchable, paginated transcription history stored in SQLite, grouped by day,
  with per-entry model/cost metadata and one-click copy
- Automatic language detection

## Requirements

- macOS 26 (Tahoe) or later — the UI uses `NSGlassEffectView` and the macOS 26
  sidebar APIs
- Apple silicon
- Python 3.14+ to build from source

## Install

Open `LiteWhisper-<version>.dmg` and drag **LiteWhisper** onto **Applications**.

The app is ad-hoc signed, so on a machine other than the one that built it
Gatekeeper will block the first launch. Right-click the app and choose **Open**,
or clear the quarantine attribute:

```bash
xattr -dr com.apple.quarantine /Applications/LiteWhisper.app
```

## Permissions

macOS requires three permissions, and they must be granted **in this order** —
each one depends on the previous:

1. **Accessibility** — to capture the hotkey and paste text
2. **Input Monitoring** — to stop Option + Space leaking into the app underneath
3. **Microphone** — to record audio

The app's Permissions page shows live status for all three, links straight to
the relevant System Settings pane, and can reset the permissions and relaunch.

## Build from source

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python main.py
```

## Packaging

```bash
./package.sh
```

Produces `dist/LiteWhisper-<version>.dmg`. The version is read from
`CFBundleShortVersionString` in `setup.py`; bump it there before a release.

## Where data lives

| Path | Contents |
| --- | --- |
| `~/.config/lite-whisper/config.json` | Settings, including the API key |
| `~/.config/lite-whisper/history.db` | Transcription history (SQLite) |
| `~/.config/lite-whisper/models/` | Downloaded local Whisper models |
| `~/.config/lite-whisper/app.log` | Runtime error log |
| `~/.config/lite-whisper/crash.log` | Native fault stack traces (if any) |

Nothing is written inside the repository.

## Licence

MIT
