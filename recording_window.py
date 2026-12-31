"""The floating recording overlay.

A borderless, non-activating `NSPanel` with macOS 26 Liquid Glass and an
Apple Intelligence / Gemini-inspired Aurora glow. Sits above every other
window (including full-screen apps) and never takes focus, so recording never
interrupts whatever the user is typing into.

States:
  idle        subtle resting Aurora accent line (only visible with "always show")
  recording   silky animated Aurora waveform + GPU-rotated Aurora glass rim
  live        cool-shifted cyan/violet Aurora waveform + rim
  processing  flowing multi-ribbon Aurora waves + brisk rim glow while transcribing
"""

import math
from collections import deque

import objc
from AppKit import (
    NSAnimationContext,
    NSBezierPath,
    NSBezelStyleRounded,
    NSButton,
    NSColor,
    NSEvent,
    NSFont,
    NSFontWeightMedium,
    NSFontWeightSemibold,
    NSGlassEffectView,
    NSGradient,
    NSImage,
    NSImageSymbolConfiguration,
    NSMakePoint,
    NSMakeRect,
    NSPanel,
    NSPointInRect,
    NSScreen,
    NSTextField,
    NSTimer,
    NSView,
    NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorFullScreenAuxiliary,
    NSWindowCollectionBehaviorStationary,
    NSWindowStyleMaskBorderless,
    NSWindowStyleMaskNonactivatingPanel,
)

import aurora
import config
import overlay_dock
import panel_shadow
from ui_helpers import ButtonTarget, keep_alive

STYLE_CLASSIC = "classic"
STYLE_MINI = "mini"
STYLE_NONE = "none"

CLASSIC_SIZE = (308.0, 92.0)
MINI_SIZE = (154.0, 40.0)
CONFIRM_SIZE = (264.0, 98.0)
CORNER_RADIUS = 18.0
MINI_CORNER_RADIUS = 20.0

# Transparent slack around the glass so the drop shadow and Aurora halo can
# fade out inside the window instead of being clipped at its edge.
SHADOW_PADDING = panel_shadow.padding()

# Visual gain on the bars. Normal speech measures around half of the meter's
# range, so lifting it makes the waveform expressive without touching the
# underlying 0-1 loudness reading.
METER_GAIN = 1.38

FPS = 30.0
HISTORY_LENGTH = 54  # waveform samples kept on screen

_panel = None
_meter = None
_aurora_border = None
_pulse_dot = None
_hint_label = None
_title_label = None
_state = "idle"
_stop_callback = None
_live_stop_callback = None
_style = STYLE_CLASSIC
_confirm_panel = None
_confirm_on_stop = None
_confirm_on_dismiss = None
_stop_button_target = None


# ---------------------------------------------------------------- docking


def _current_size():
    """Size of the visible glass box."""
    return MINI_SIZE if _style == STYLE_MINI else CLASSIC_SIZE


def _current_corner_radius():
    return MINI_CORNER_RADIUS if _style == STYLE_MINI else CORNER_RADIUS


def _panel_size():
    """Size of the window, which is the glass plus its transparent shadow slack."""
    width, height = _current_size()
    return (width + SHADOW_PADDING * 2, height + SHADOW_PADDING * 2)


def _move_to_dock(dock_name, animate=False):
    # Docking is measured against the visible box, so the shadow padding
    # does not push the panel away from the screen edge.
    points = overlay_dock.dock_points(_current_size())
    center = points.get(dock_name) or points.get(config.DEFAULTS["recording_window_dock"])
    if center is None or _panel is None:
        return
    width, height = _panel_size()
    frame = NSMakeRect(center[0] - width / 2.0, center[1] - height / 2.0, width, height)
    _panel.setFrame_display_animate_(frame, True, animate)


def _nearest_dock():
    """The dock slot closest to where the panel was dropped."""
    frame = _panel.frame()
    cx = frame.origin.x + frame.size.width / 2.0
    cy = frame.origin.y + frame.size.height / 2.0
    return overlay_dock.nearest_dock((cx, cy), _current_size())


# ------------------------------------------------------------------ views


class DragView(NSView):
    """The panel background. Dragging it anywhere re-docks the overlay."""

    def initWithFrame_(self, frame):
        self = objc.super(DragView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._drag_origin = None
        return self

    def hitTest_(self, point):
        # The window is larger than the glass by SHADOW_PADDING on every
        # side. That slack is invisible, so it must also be untouchable —
        # otherwise a click just outside the panel would be swallowed here
        # instead of reaching the app underneath.
        local = self.convertPoint_fromView_(point, self.superview())
        bounds = self.bounds()
        visible = NSMakeRect(
            SHADOW_PADDING,
            SHADOW_PADDING,
            bounds.size.width - SHADOW_PADDING * 2,
            bounds.size.height - SHADOW_PADDING * 2,
        )
        if not NSPointInRect(local, visible):
            return None
        return objc.super(DragView, self).hitTest_(point)

    def mouseDown_(self, event):
        window = self.window()
        if window is None:
            return
        frame = window.frame()
        location = NSEvent.mouseLocation()
        self._drag_origin = (location.x - frame.origin.x, location.y - frame.origin.y)

    def mouseDragged_(self, event):
        if self._drag_origin is None or self.window() is None:
            return
        location = NSEvent.mouseLocation()
        self.window().setFrameOrigin_(
            NSMakePoint(location.x - self._drag_origin[0], location.y - self._drag_origin[1])
        )

    def mouseUp_(self, event):
        if self._drag_origin is None:
            return
        self._drag_origin = None
        dock = _nearest_dock()
        if dock is None:
            return
        cfg = config.load()
        cfg["recording_window_dock"] = dock
        config.save(cfg)
        _move_to_dock(dock, animate=True)


class MeterView(NSView):
    """Draws the Aurora waveform, resting gradient line, and processing ribbons."""

    def initWithFrame_(self, frame):
        self = objc.super(MeterView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._levels = deque([0.0] * HISTORY_LENGTH, maxlen=HISTORY_LENGTH)
        self._smoothed_level = 0.0
        self._level_source = None
        self._phase = 0.0
        self._color_phase = 0.0
        return self

    @objc.python_method
    def set_level_source(self, source):
        self._level_source = source

    @objc.python_method
    def reset(self):
        self._levels = deque([0.0] * HISTORY_LENGTH, maxlen=HISTORY_LENGTH)
        self._smoothed_level = 0.0
        self._phase = 0.0

    def tick_(self, timer):
        if _state in ("recording", "live"):
            try:
                raw = self._level_source() if self._level_source else 0.0
            except Exception:
                raw = 0.0
            # Fast attack, smooth decay so the waveform feels fluid and alive.
            alpha = 0.65 if raw > self._smoothed_level else 0.32
            self._smoothed_level += (raw - self._smoothed_level) * alpha
            self._levels.append(self._smoothed_level)
            self._color_phase = (self._color_phase + 0.0055) % 1.0
        elif _state == "processing":
            self._phase += 0.20
            self._color_phase = (self._color_phase + 0.009) % 1.0
            if _title_label is not None:
                # Subtle breathing shimmer on "Transcribing..."
                shimmer = 0.72 + 0.28 * (0.5 + 0.5 * math.sin(self._phase * 0.65))
                _title_label.setAlphaValue_(shimmer)
        self.setNeedsDisplay_(True)

    def drawRect_(self, rect):
        bounds = self.bounds()
        if _state in ("recording", "live"):
            self._draw_waveform(bounds)
        elif _state == "processing":
            self._draw_aurora_ribbons(bounds)
        else:
            self._draw_resting_line(bounds)

    @objc.python_method
    def _draw_resting_line(self, bounds):
        """A calm, static horizontal Aurora accent hairline when idle."""
        width, height = bounds.size.width, bounds.size.height
        mid = height / 2.0
        pill = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            NSMakeRect(2.0, mid - 1.25, max(2.0, width - 4.0), 2.5), 1.25, 1.25
        )
        colors = [
            aurora.sample_ns_color(0.0, alpha=0.18),
            aurora.sample_ns_color(0.25, alpha=0.52),
            aurora.sample_ns_color(0.55, alpha=0.58),
            aurora.sample_ns_color(0.85, alpha=0.18),
        ]
        grad = NSGradient.alloc().initWithColors_(colors)
        if grad is not None:
            grad.drawInBezierPath_angle_(pill, 0.0)
        else:
            NSColor.secondaryLabelColor().setFill()
            pill.fill()

    @objc.python_method
    def _draw_waveform(self, bounds):
        count = len(self._levels)
        if not count:
            return
        stops = aurora.AURORA_LIVE_STOPS if _state == "live" else aurora.AURORA_STOPS
        gap = 2.0
        bar_width = max(2.0, (bounds.size.width - gap * (count - 1)) / count)
        mid = bounds.size.height / 2.0
        max_half = mid - 2.0

        for i, level in enumerate(self._levels):
            t = i / max(1, count - 1)
            # Gentle edge fade keeps the waveform tucked softly inside the glass.
            edge_fade = math.sin(t * math.pi) ** 0.35
            amp = min(1.0, level * METER_GAIN)
            half = max(1.4, amp * max_half)
            x = i * (bar_width + gap)

            # Soft outer bloom behind louder peaks for a luminous Aurora feel.
            if amp > 0.25:
                glow_alpha = min(0.32, (amp - 0.20) * 0.40) * (0.45 + 0.55 * edge_fade)
                aurora.sample_ns_color(
                    t * 0.75, phase=self._color_phase, alpha=glow_alpha, stops=stops
                ).setFill()
                glow_pad = 1.6
                glow_w = bar_width + glow_pad * 2.0
                glow_h = min(bounds.size.height, half * 2.0 + glow_pad * 2.0)
                glow_path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    NSMakeRect(x - glow_pad, mid - glow_h / 2.0, glow_w, glow_h),
                    glow_w / 2.0,
                    glow_w / 2.0,
                )
                glow_path.fill()

            bar_alpha = (0.42 + 0.56 * max(edge_fade, amp))
            aurora.sample_ns_color(
                t * 0.75, phase=self._color_phase, alpha=bar_alpha, stops=stops
            ).setFill()
            path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                NSMakeRect(x, mid - half, bar_width, half * 2.0),
                bar_width / 2.0,
                bar_width / 2.0,
            )
            path.fill()

    @objc.python_method
    def _draw_aurora_ribbons(self, bounds):
        """Intertwined flowing Aurora ribbons while transcription is in flight."""
        width, height = bounds.size.width, bounds.size.height
        mid = height / 2.0
        amplitude = min(mid - 3.5, height * 0.34)
        steps = max(2, int(width // 3))

        ribbons = (
            (1.15, 1.05, 0.00, 0.92, 2.2),
            (1.65, -0.75, 0.28, 0.75, 2.0),
            (2.25, 0.52, 0.56, 0.58, 1.8),
            (0.85, -0.40, 0.78, 0.45, 1.6),
        )

        for wavelength, speed, color_offset, alpha, line_w in ribbons:
            path = NSBezierPath.bezierPath()
            path.setLineCapStyle_(1)
            for step in range(steps + 1):
                x = width * (step / steps)
                t = x / width * math.pi * 2.0 * wavelength
                envelope = math.sin(x / width * math.pi)
                y = mid + math.sin(t + self._phase * speed) * amplitude * envelope
                point = NSMakePoint(x, y)
                if step == 0:
                    path.moveToPoint_(point)
                else:
                    path.lineToPoint_(point)

            # Soft wider under-glow ribbon
            aurora.sample_ns_color(
                color_offset, phase=self._color_phase, alpha=alpha * 0.24
            ).setStroke()
            path.setLineWidth_(line_w * 2.8)
            path.stroke()

            # Crisp bright ribbon core
            aurora.sample_ns_color(
                color_offset, phase=self._color_phase, alpha=alpha
            ).setStroke()
            path.setLineWidth_(line_w)
            path.stroke()


# ---------------------------------------------------------------- building


def _stop_button(symbol, size):
    global _stop_button_target
    button = NSButton.alloc().initWithFrame_(NSMakeRect(0, 0, size, size))
    image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, "Stop")
    if image is not None:
        configuration = NSImageSymbolConfiguration.configurationWithPointSize_weight_(
            size * 0.62, NSFontWeightMedium
        )
        button.setImage_(image.imageWithSymbolConfiguration_(configuration))
    button.setBordered_(False)
    button.setContentTintColor_(NSColor.systemPinkColor())
    _stop_button_target = ButtonTarget.alloc().initWithCallback_(lambda _sender: _on_stop_clicked())
    button.setTarget_(_stop_button_target)
    button.setAction_("clicked:")
    return button


def _label(text, size, color, weight=NSFontWeightMedium):
    field = NSTextField.alloc().init()
    field.setStringValue_(text)
    field.setBezeled_(False)
    field.setDrawsBackground_(False)
    field.setEditable_(False)
    field.setSelectable_(False)
    field.setFont_(NSFont.systemFontOfSize_weight_(size, weight))
    field.setTextColor_(color)
    return field


def _build_panel():
    global _panel, _meter, _aurora_border, _pulse_dot, _hint_label, _title_label

    width, height = _current_size()
    corner_radius = _current_corner_radius()
    panel_width, panel_height = _panel_size()

    panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, panel_width, panel_height),
        NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
        2,
        False,
    )
    panel.setLevel_(25)  # NSStatusWindowLevel: above normal and floating windows
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    panel.setHasShadow_(False)
    panel.setHidesOnDeactivate_(False)
    panel.setBecomesKeyOnlyIfNeeded_(True)
    panel.setMovableByWindowBackground_(False)  # handled by DragView, so drops can snap
    panel.setCollectionBehavior_(
        NSWindowCollectionBehaviorCanJoinAllSpaces
        | NSWindowCollectionBehaviorFullScreenAuxiliary
        | NSWindowCollectionBehaviorStationary
    )

    background = DragView.alloc().initWithFrame_(
        NSMakeRect(0, 0, panel_width, panel_height)
    )
    panel.setContentView_(background)

    content = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, width, height))

    if _style == STYLE_MINI:
        _meter = MeterView.alloc().initWithFrame_(NSMakeRect(14, 9, width - 54, height - 18))
        content.addSubview_(_meter)
        stop = _stop_button("stop.circle.fill", 22)
        stop.setFrame_(NSMakeRect(width - 33, (height - 22) / 2.0, 22, 22))
        content.addSubview_(stop)
        _title_label = None
        _hint_label = None
        _pulse_dot = None
    else:
        _pulse_dot = aurora.PulseDotView.alloc().initWithFrame_(
            NSMakeRect(16, height - 24, 8, 8)
        )
        content.addSubview_(_pulse_dot)

        _title_label = _label("Recording", 12.0, NSColor.labelColor(), weight=NSFontWeightSemibold)
        _title_label.setFrame_(NSMakeRect(30, height - 29, width - 76, 17))
        content.addSubview_(_title_label)

        stop = _stop_button("stop.circle.fill", 24)
        stop.setFrame_(NSMakeRect(width - 40, height - 33, 24, 24))
        content.addSubview_(stop)

        _meter = MeterView.alloc().initWithFrame_(NSMakeRect(16, 27, width - 32, 28))
        content.addSubview_(_meter)

        _hint_label = _label(
            "\u2325Space to stop \u00b7 esc to cancel", 10.0, NSColor.secondaryLabelColor()
        )
        _hint_label.setFrame_(NSMakeRect(16, 8, width - 32, 14))
        content.addSubview_(_hint_label)

    glass_frame = NSMakeRect(SHADOW_PADDING, SHADOW_PADDING, width, height)
    for shadow in panel_shadow.shadow_views(glass_frame, corner_radius):
        background.addSubview_(shadow)
    glass = _glass_view(glass_frame, corner_radius)
    glass.setContentView_(content)
    background.addSubview_(glass)

    # Rotating GPU Aurora rim sits above the glass (hitTest returns None so
    # dragging and the stop button remain untouched).
    _aurora_border = aurora.AuroraBorderView.alloc().initWithFrame_cornerRadius_lineWidth_(
        glass_frame, corner_radius, 2.0
    )
    background.addSubview_(_aurora_border)

    _panel = panel
    _move_to_dock(config.load()["recording_window_dock"])
    return panel


_timer = None


def _set_animating(animating):
    """Run the redraw timer only while something actually moves.

    The overlay can sit on screen all day in "always show" mode, and the
    resting line is static, so an unconditional 30fps timer would wake the
    CPU forever for nothing.
    """
    global _timer
    if animating and _timer is None and _meter is not None:
        _timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            1.0 / FPS, _meter, "tick:", None, True
        )
    elif not animating and _timer is not None:
        _timer.invalidate()
        _timer = None


def _glass_view(frame, corner_radius=CORNER_RADIUS):
    """The Liquid Glass backing macOS 26 uses for floating elements."""
    glass = NSGlassEffectView.alloc().initWithFrame_(frame)
    glass.setCornerRadius_(corner_radius)
    glass.setWantsLayer_(True)
    return glass


def _on_stop_clicked():
    callback = _live_stop_callback if _state == "live" else _stop_callback
    if callback is not None:
        callback()


# ------------------------------------------------------ stop confirmation


class _FirstMouseButton(NSButton):
    """A button that answers the first click even while the app is in the
    background, which is how the whole overlay behaves. Without this the
    first click would only activate the app and the answer would be lost."""

    def acceptsFirstMouse_(self, event):
        return True


def _confirm_button(title, callback):
    button = _FirstMouseButton.alloc().initWithFrame_(NSMakeRect(0, 0, 76.0, 26.0))
    button.setTitle_(title)
    button.setBezelStyle_(NSBezelStyleRounded)
    target = ButtonTarget.alloc().initWithCallback_(lambda _sender: callback())
    keep_alive(target)
    button.setTarget_(target)
    button.setAction_("clicked:")
    return button


def _accept_confirm():
    global _confirm_on_stop
    callback = _confirm_on_stop
    dismiss_stop_prompt()
    if callback is not None:
        callback()


def _dismiss_confirm():
    global _confirm_on_dismiss
    callback = _confirm_on_dismiss
    dismiss_stop_prompt()
    if callback is not None:
        callback()


def _build_confirm_panel():
    global _confirm_panel

    width, height = CONFIRM_SIZE
    panel_width = width + SHADOW_PADDING * 2
    panel_height = height + SHADOW_PADDING * 2

    panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, panel_width, panel_height),
        NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
        2,
        False,
    )
    panel.setLevel_(26)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(NSColor.clearColor())
    panel.setHasShadow_(False)
    panel.setHidesOnDeactivate_(False)
    panel.setBecomesKeyOnlyIfNeeded_(True)
    panel.setMovableByWindowBackground_(False)
    panel.setCollectionBehavior_(
        NSWindowCollectionBehaviorCanJoinAllSpaces
        | NSWindowCollectionBehaviorFullScreenAuxiliary
        | NSWindowCollectionBehaviorStationary
    )

    background = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, panel_width, panel_height))
    panel.setContentView_(background)

    content = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, width, height))

    question = _label("Stop recording?", 12.5, NSColor.labelColor(), weight=NSFontWeightSemibold)
    question.setFrame_(NSMakeRect(16, height - 32, width - 32, 17))
    content.addSubview_(question)

    detail = _label("The recording will be discarded.", 10.5, NSColor.secondaryLabelColor())
    detail.setFrame_(NSMakeRect(16, height - 51, width - 32, 14))
    content.addSubview_(detail)

    button_width, button_height = 76.0, 26.0
    no = _confirm_button("No", _dismiss_confirm)
    no.setFrame_(NSMakeRect(width - 16 - button_width, 12, button_width, button_height))
    yes = _confirm_button("Yes", _accept_confirm)
    yes.setFrame_(
        NSMakeRect(width - 16 - button_width * 2 - 8, 12, button_width, button_height)
    )
    content.addSubview_(no)
    content.addSubview_(yes)

    glass_frame = NSMakeRect(SHADOW_PADDING, SHADOW_PADDING, width, height)
    for shadow in panel_shadow.shadow_views(glass_frame, CORNER_RADIUS):
        background.addSubview_(shadow)
    glass = _glass_view(glass_frame, CORNER_RADIUS)
    glass.setContentView_(content)
    background.addSubview_(glass)

    border = aurora.AuroraBorderView.alloc().initWithFrame_cornerRadius_lineWidth_(
        glass_frame, CORNER_RADIUS, 1.5
    )
    border.set_state(active=False, idle_opacity=0.45)
    background.addSubview_(border)

    _confirm_panel = panel
    return panel


def _position_confirm_panel():
    width = CONFIRM_SIZE[0] + SHADOW_PADDING * 2
    height = CONFIRM_SIZE[1] + SHADOW_PADDING * 2

    if _panel is not None and _panel.isVisible():
        anchor_frame = _panel.frame()
        screen = _panel.screen() or NSScreen.mainScreen()
    else:
        anchor_frame = None
        screen = NSScreen.mainScreen()

    if screen is None:
        _confirm_panel.center()
        return

    visible = screen.visibleFrame()
    if anchor_frame is not None:
        x = anchor_frame.origin.x + (anchor_frame.size.width - width) / 2.0
        y = anchor_frame.origin.y + anchor_frame.size.height + 6.0
        # Below the overlay when the overlay is docked along the top edge.
        if y + height > visible.origin.y + visible.size.height:
            y = anchor_frame.origin.y - height - 6.0
    else:
        # No overlay on screen (style "none"): park it near the top centre.
        x = visible.origin.x + (visible.size.width - width) / 2.0
        y = visible.origin.y + visible.size.height - height - 60.0

    x = max(
        visible.origin.x + 6.0,
        min(x, visible.origin.x + visible.size.width - width - 6.0),
    )
    y = max(
        visible.origin.y + 6.0,
        min(y, visible.origin.y + visible.size.height - height - 6.0),
    )
    _confirm_panel.setFrameOrigin_(NSMakePoint(x, y))


def prompt_stop(on_stop, on_dismiss=None):
    """Ask "Stop recording?" in a floating panel that never steals focus.

    Yes runs `on_stop`; No dismisses the prompt and the recording carries on.
    Must run on the main thread.
    """
    global _confirm_on_stop, _confirm_on_dismiss
    _confirm_on_stop = on_stop
    _confirm_on_dismiss = on_dismiss
    if _confirm_panel is None:
        _build_confirm_panel()
    _position_confirm_panel()
    _confirm_panel.orderFrontRegardless()


def dismiss_stop_prompt():
    if _confirm_panel is not None:
        _confirm_panel.orderOut_(None)


# ------------------------------------------------------------------- API


def configure(stop_callback, level_source, live_stop_callback=None):
    """Wire the overlay to the app. Called once at startup."""
    global _stop_callback, _live_stop_callback
    _stop_callback = stop_callback
    _live_stop_callback = live_stop_callback
    _rebuild_if_needed(level_source)


_level_source = None


def _rebuild_if_needed(level_source=None):
    """Rebuild the panel when the configured style changes."""
    global _panel, _aurora_border, _pulse_dot, _style, _level_source
    if level_source is not None:
        _level_source = level_source

    style = config.load()["recording_window_style"]
    if style == STYLE_NONE:
        if _panel is not None:
            _set_animating(False)
            if _aurora_border is not None:
                _aurora_border.set_state(active=False)
            _panel.orderOut_(None)
        _style = style
        return

    if _panel is not None and style == _style:
        return

    if _panel is not None:
        _set_animating(False)
        if _aurora_border is not None:
            _aurora_border.set_state(active=False)
        _panel.orderOut_(None)
        _panel = None
        _aurora_border = None
        _pulse_dot = None

    _style = style
    _build_panel()
    if _meter is not None and _level_source is not None:
        _meter.set_level_source(_level_source)


def _sync_aurora_effects(state):
    if _aurora_border is not None:
        if state == "recording":
            _aurora_border.set_state(
                active=True, speed=4.2, intensity=0.95, stops=aurora.AURORA_STOPS
            )
        elif state == "live":
            _aurora_border.set_state(
                active=True, speed=3.6, intensity=0.95, stops=aurora.AURORA_LIVE_STOPS
            )
        elif state == "processing":
            _aurora_border.set_state(
                active=True, speed=2.4, intensity=1.0, stops=aurora.AURORA_STOPS
            )
        else:
            _aurora_border.set_state(
                active=False, idle_opacity=0.26, stops=aurora.AURORA_STOPS
            )

    if _pulse_dot is not None:
        if state == "recording":
            _pulse_dot.set_appearance((0.93, 0.28, 0.60), pulsing=True)
        elif state == "live":
            _pulse_dot.set_appearance((0.13, 0.83, 0.93), pulsing=True)
        elif state == "processing":
            _pulse_dot.set_appearance((0.55, 0.36, 0.96), pulsing=True)
        else:
            _pulse_dot.set_appearance((0.52, 0.56, 0.66), pulsing=False)


def _show_panel_smoothly():
    was_visible = _panel.isVisible()
    if not was_visible:
        _panel.setAlphaValue_(0.0)
    _panel.orderFrontRegardless()
    if not was_visible:
        NSAnimationContext.beginGrouping()
        NSAnimationContext.currentContext().setDuration_(0.16)
        _panel.animator().setAlphaValue_(1.0)
        NSAnimationContext.endGrouping()


def set_state(state):
    """Move the overlay to "idle", "recording", "live", or "processing".

    Must run on the main thread; callers on worker threads should hand this
    to AppHelper.callAfter.
    """
    global _state
    _state = state

    cfg = config.load()
    if cfg["recording_window_style"] == STYLE_NONE:
        _set_animating(False)
        if _aurora_border is not None:
            _aurora_border.set_state(active=False)
        if _panel is not None:
            _panel.orderOut_(None)
        return

    _rebuild_if_needed()
    if _panel is None:
        return

    if state in ("recording", "live") and _meter is not None:
        _meter.reset()

    if _title_label is not None:
        _title_label.setAlphaValue_(1.0)
        _title_label.setStringValue_(
            {
                "recording": "Recording",
                "live": "Live Dictation",
                "processing": "Transcribing…",
            }.get(state, "Ready")
        )
    if _hint_label is not None:
        if state == "live":
            hint = "\u21e7\u2325Space to stop \u00b7 esc to cancel"
        elif state == "recording":
            hint = "\u2325Space to stop \u00b7 esc to cancel"
        elif state == "processing":
            hint = "Cleaning audio & generating text"
        else:
            hint = "\u2325Space to start \u00b7 esc to cancel"
        _hint_label.setStringValue_(hint)

    if state == "idle" and not cfg["recording_window_always_show"]:
        _set_animating(False)
        _sync_aurora_effects("idle")
        _panel.orderOut_(None)
    else:
        _move_to_dock(cfg["recording_window_dock"])
        _show_panel_smoothly()
        _sync_aurora_effects(state)
        _set_animating(state in ("recording", "live", "processing"))
        if _meter is not None:
            _meter.setNeedsDisplay_(True)


def refresh_from_config():
    """Re-apply settings after the user saves them."""
    _rebuild_if_needed()
    set_state(_state)
