"""Transcribe File page — drop or pick any audio file and transcribe it using
whichever engine (local or cloud) is configured in Settings.

Supports drag-and-drop directly onto the Aurora drop card as well as the
native file picker.
"""

import threading
from pathlib import Path

import objc
from AppKit import (
    NSBox,
    NSBoxCustom,
    NSColor,
    NSDragOperationCopy,
    NSDragOperationNone,
    NSFont,
    NSFontWeightSemibold,
    NSImage,
    NSImageSymbolConfiguration,
    NSImageView,
    NSMakeRect,
    NSModalResponseOK,
    NSNoBorder,
    NSNoTitle,
    NSOpenPanel,
    NSPasteboardTypeFileURL,
    NSProgressIndicator,
    NSProgressIndicatorBarStyle,
    NSScrollView,
    NSTextAlignmentCenter,
    NSTextView,
    NSTimer,
    NSView,
    NSViewWidthSizable,
)
from Foundation import NSObject, NSURL
from PyObjCTools import AppHelper

import api_errors
import aurora
import file_transcribe
import nsui
import output
import theme
from ui_helpers import keep_alive

RESULT_MIN_HEIGHT = 240.0
_SUPPORTED_EXTS = {ext.lower() for ext in file_transcribe.AUDIO_EXTENSIONS}

_drop_zone = None
_drop_border = None
_progress = None
_title_label = None
_status_label = None
_word_count_label = None
_result_view = None
_copy_button = None
_choose_button = None
_busy = False


def _extract_audio_path(dragging_info):
    pb = dragging_info.draggingPasteboard()
    url_str = pb.stringForType_(NSPasteboardTypeFileURL)
    if not url_str:
        return None
    url = NSURL.URLWithString_(url_str)
    if url is None:
        return None
    path = url.path()
    if not path:
        return None
    ext = Path(path).suffix.lstrip(".").lower()
    return path if ext in _SUPPORTED_EXTS else None


class _CopyResetTarget(NSObject):
    def resetCopyTitle_(self, timer):
        if _copy_button is not None:
            _copy_button.setTitle_("Copy Transcript")


_copy_reset_target = None


class DropZoneView(NSView):
    """Drag-and-drop host for audio files with Aurora border activation."""

    def initWithCallback_(self, on_drop):
        self = objc.super(DropZoneView, self).init()
        if self is None:
            return None
        self._on_drop = on_drop
        self.registerForDraggedTypes_([NSPasteboardTypeFileURL])
        return self

    def draggingEntered_(self, sender):
        if _busy or _extract_audio_path(sender) is None:
            return NSDragOperationNone
        if _drop_border is not None:
            _drop_border.set_state(active=True, speed=2.6, intensity=1.0)
        return NSDragOperationCopy

    def draggingExited_(self, sender):
        if not _busy and _drop_border is not None:
            _drop_border.set_state(active=False, idle_opacity=0.28)

    def prepareForDragOperation_(self, sender):
        return (not _busy) and (_extract_audio_path(sender) is not None)

    def performDragOperation_(self, sender):
        path = _extract_audio_path(sender)
        if not _busy and _drop_border is not None:
            _drop_border.set_state(active=False, idle_opacity=0.28)
        if path is None:
            return False
        self._on_drop(path)
        return True


def build():
    global _drop_zone, _drop_border, _progress, _title_label, _status_label
    global _word_count_label, _result_view, _copy_button, _choose_button
    global _copy_reset_target

    _copy_reset_target = _CopyResetTarget.alloc().init()
    keep_alive(_copy_reset_target)

    drop_zone = nsui.anchor(DropZoneView.alloc().initWithCallback_(_start))
    _drop_zone = drop_zone

    bg = nsui.anchor(
        aurora.AuroraBackgroundView.alloc().initWithCornerRadius_opacity_(
            theme.CARD_CORNER_RADIUS, 0.13
        )
    )
    drop_zone.addSubview_(bg)
    nsui.pin(bg, drop_zone)

    icon_view = nsui.anchor(NSImageView.alloc().init())
    sym = NSImage.imageWithSystemSymbolName_accessibilityDescription_(
        "waveform.badge.plus", "Transcribe audio file"
    )
    if sym is not None:
        cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_(
            26.0, NSFontWeightSemibold
        )
        sym = sym.imageWithSymbolConfiguration_(cfg)
        sym.setTemplate_(True)
        icon_view.setImage_(sym)
    icon_view.setContentTintColor_(theme.AURORA_INDIGO)

    _title_label = nsui.label(
        "Drop an audio file here", size=14.0, weight=NSFontWeightSemibold
    )
    _title_label.setAlignment_(NSTextAlignmentCenter)

    _status_label = nsui.secondary(
        "Supports WAV, MP3, M4A, AIFF, OPUS, OGG, MP4, CAF — any length.",
        size=11.5,
        multiline=True,
    )
    _status_label.setAlignment_(NSTextAlignmentCenter)

    _choose_button = nsui.button("Choose Audio File…", _on_choose)

    progress = nsui.anchor(NSProgressIndicator.alloc().init())
    progress.setStyle_(NSProgressIndicatorBarStyle)
    progress.setIndeterminate_(False)
    progress.setMinValue_(0.0)
    progress.setMaxValue_(1.0)
    progress.setDoubleValue_(0.0)
    progress.setHidden_(True)
    _progress = progress

    for v in (icon_view, _title_label, _status_label, _choose_button, progress):
        drop_zone.addSubview_(v)

    nsui.activate([
        icon_view.topAnchor().constraintEqualToAnchor_constant_(drop_zone.topAnchor(), 20.0),
        icon_view.centerXAnchor().constraintEqualToAnchor_(drop_zone.centerXAnchor()),
        icon_view.widthAnchor().constraintEqualToConstant_(34.0),
        icon_view.heightAnchor().constraintEqualToConstant_(34.0),

        _title_label.topAnchor().constraintEqualToAnchor_constant_(icon_view.bottomAnchor(), 8.0),
        _title_label.leadingAnchor().constraintEqualToAnchor_constant_(drop_zone.leadingAnchor(), 20.0),
        _title_label.trailingAnchor().constraintEqualToAnchor_constant_(drop_zone.trailingAnchor(), -20.0),

        _status_label.topAnchor().constraintEqualToAnchor_constant_(_title_label.bottomAnchor(), 4.0),
        _status_label.leadingAnchor().constraintEqualToAnchor_constant_(drop_zone.leadingAnchor(), 24.0),
        _status_label.trailingAnchor().constraintEqualToAnchor_constant_(drop_zone.trailingAnchor(), -24.0),

        _choose_button.topAnchor().constraintEqualToAnchor_constant_(_status_label.bottomAnchor(), 12.0),
        _choose_button.centerXAnchor().constraintEqualToAnchor_(drop_zone.centerXAnchor()),

        progress.topAnchor().constraintEqualToAnchor_constant_(_choose_button.bottomAnchor(), 12.0),
        progress.leadingAnchor().constraintEqualToAnchor_constant_(drop_zone.leadingAnchor(), 28.0),
        progress.trailingAnchor().constraintEqualToAnchor_constant_(drop_zone.trailingAnchor(), -28.0),
        progress.bottomAnchor().constraintEqualToAnchor_constant_(drop_zone.bottomAnchor(), -16.0),
    ])

    _drop_border = nsui.anchor(
        aurora.AuroraBorderView.alloc().initWithFrame_cornerRadius_lineWidth_(
            NSMakeRect(0, 0, 100, 100), theme.CARD_CORNER_RADIUS, 1.8
        )
    )
    _drop_border.set_state(active=False, idle_opacity=0.28)
    drop_zone.addSubview_(_drop_border)
    nsui.pin(_drop_border, drop_zone)

    # Transcript header bar: title on left, word count + copy button on right.
    transcript_header = nsui.anchor(NSView.alloc().init())
    transcript_heading = nsui.heading("Transcript")
    _word_count_label = nsui.secondary("", size=11.0)
    _copy_button = nsui.button("Copy Transcript", _on_copy)
    _copy_button.setEnabled_(False)
    right_controls = nsui.hstack_control([_word_count_label, _copy_button], spacing=10.0)

    transcript_header.addSubview_(transcript_heading)
    transcript_header.addSubview_(right_controls)
    nsui.activate([
        transcript_heading.leadingAnchor().constraintEqualToAnchor_(
            transcript_header.leadingAnchor()
        ),
        transcript_heading.centerYAnchor().constraintEqualToAnchor_(
            transcript_header.centerYAnchor()
        ),
        right_controls.trailingAnchor().constraintEqualToAnchor_(
            transcript_header.trailingAnchor()
        ),
        right_controls.topAnchor().constraintEqualToAnchor_(transcript_header.topAnchor()),
        right_controls.bottomAnchor().constraintEqualToAnchor_(transcript_header.bottomAnchor()),
    ])

    result_view = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, 100, 100))
    result_view.setEditable_(False)
    result_view.setSelectable_(True)
    result_view.setRichText_(False)
    result_view.setDrawsBackground_(False)
    result_view.setFont_(NSFont.systemFontOfSize_(13.5))
    result_view.setTextColor_(theme.TEXT_PRIMARY)
    result_view.setVerticallyResizable_(True)
    result_view.setHorizontallyResizable_(False)
    result_view.setAutoresizingMask_(NSViewWidthSizable)
    result_view.textContainer().setWidthTracksTextView_(True)
    result_view.setTextContainerInset_((12.0, 12.0))
    _result_view = result_view

    scroll = nsui.anchor(NSScrollView.alloc().init())
    scroll.setDrawsBackground_(False)
    scroll.setHasVerticalScroller_(True)
    scroll.setAutohidesScrollers_(True)
    scroll.setBorderType_(NSNoBorder)
    scroll.setDocumentView_(result_view)
    nsui.activate([scroll.heightAnchor().constraintGreaterThanOrEqualToConstant_(RESULT_MIN_HEIGHT)])

    result_box = nsui.anchor(NSBox.alloc().init())
    result_box.setBoxType_(NSBoxCustom)
    result_box.setTitlePosition_(NSNoTitle)
    result_box.setBorderWidth_(1.0)
    result_box.setBorderColor_(NSColor.separatorColor().colorWithAlphaComponent_(0.35))
    result_box.setCornerRadius_(theme.GROUP_CORNER_RADIUS)
    result_box.setFillColor_(theme.GROUP_FILL)
    result_box.setContentViewMargins_((0.0, 0.0))
    result_box.setContentView_(scroll)
    nsui.pin(scroll, result_box)

    transcript_section = nsui.vstack([transcript_header, result_box], spacing=8.0)

    return nsui.scroll_page([
        drop_zone,
        transcript_section,
    ])


def _on_choose():
    if _busy:
        return
    panel = NSOpenPanel.openPanel()
    panel.setCanChooseFiles_(True)
    panel.setCanChooseDirectories_(False)
    panel.setAllowsMultipleSelection_(False)
    panel.setAllowedFileTypes_(file_transcribe.AUDIO_EXTENSIONS)
    if panel.runModal() != NSModalResponseOK:
        return
    urls = panel.URLs()
    if not urls:
        return
    path = urls[0].path()
    if path:
        _start(path)


def _on_copy():
    text = str(_result_view.string())
    if not text:
        return
    output.copy(text)
    _copy_button.setTitle_("Copied \u2713")
    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
        1.5, _copy_reset_target, "resetCopyTitle:", None, False
    )


def _start(path):
    global _busy
    if _busy:
        return
    _busy = True
    filename = Path(path).name
    _choose_button.setEnabled_(False)
    _copy_button.setEnabled_(False)
    _word_count_label.setStringValue_("")
    _result_view.setString_("")
    _progress.setHidden_(False)
    _progress.setDoubleValue_(0.0)
    _title_label.setStringValue_(f"Transcribing {filename}…")
    _status_label.setStringValue_("Decoding audio and generating transcript…")
    if _drop_border is not None:
        _drop_border.set_state(active=True, speed=2.8, intensity=1.0)

    def on_progress(fraction):
        AppHelper.callAfter(_update_progress, fraction)

    def run():
        try:
            text = file_transcribe.transcribe_file(path, on_progress=on_progress)
        except Exception as e:
            AppHelper.callAfter(_finish, None, api_errors.describe(e))
            return
        AppHelper.callAfter(_finish, text, None)

    threading.Thread(target=run, name="file-transcribe", daemon=True).start()


def _update_progress(fraction):
    _progress.setDoubleValue_(fraction)
    _status_label.setStringValue_(f"Transcribing… {int(fraction * 100)}%")


def _finish(text, error):
    global _busy
    _busy = False
    _choose_button.setEnabled_(True)
    _progress.setHidden_(True)
    if _drop_border is not None:
        _drop_border.set_state(active=False, idle_opacity=0.28)
    if error is not None:
        _title_label.setStringValue_("Transcription failed")
        _status_label.setStringValue_(error)
        return
    _title_label.setStringValue_("Drop an audio file here")
    clean_text = (text or "").strip()
    if clean_text:
        words = len(clean_text.split())
        _status_label.setStringValue_("Completed.")
        _word_count_label.setStringValue_(f"{words:,} words")
        _result_view.setString_(clean_text)
        _copy_button.setEnabled_(True)
    else:
        _status_label.setStringValue_("No speech detected in this audio file.")
        _word_count_label.setStringValue_("")
        _result_view.setString_("(no speech detected)")
        _copy_button.setEnabled_(False)
