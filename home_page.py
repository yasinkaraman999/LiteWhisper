"""Home dashboard with an Aurora hero card and live metric tiles.

Numbers come straight from history.db and config.json, refreshed on every
visit via `refresh_home()`.
"""

from AppKit import (
    NSBox,
    NSBoxCustom,
    NSColor,
    NSFont,
    NSFontWeightBold,
    NSFontWeightMedium,
    NSFontWeightSemibold,
    NSImage,
    NSImageSymbolConfiguration,
    NSImageView,
    NSNoTitle,
    NSView,
)

import aurora
import config
import history
import nsui
import theme
from resources import resource_path

HERO_ICON_SIZE = 52.0

_engine_pill_label = None
_metric_labels = {}


def _pill(text, tint=None):
    field = nsui.label(text, size=11.0, weight=NSFontWeightMedium)
    if tint is not None:
        field.setTextColor_(tint)
    else:
        field.setTextColor_(theme.TEXT_SECONDARY)

    box = nsui.anchor(NSBox.alloc().init())
    box.setBoxType_(NSBoxCustom)
    box.setTitlePosition_(NSNoTitle)
    box.setBorderWidth_(1.0)
    box.setBorderColor_(
        (tint or NSColor.separatorColor()).colorWithAlphaComponent_(0.28)
    )
    box.setCornerRadius_(9.0)
    box.setFillColor_(
        (tint or theme.GROUP_FILL).colorWithAlphaComponent_(0.14 if tint else 0.7)
    )
    box.setContentViewMargins_((0.0, 0.0))

    holder = nsui.anchor(NSView.alloc().init())
    holder.addSubview_(field)
    nsui.activate([
        field.topAnchor().constraintEqualToAnchor_constant_(holder.topAnchor(), 3.0),
        field.bottomAnchor().constraintEqualToAnchor_constant_(holder.bottomAnchor(), -3.0),
        field.leadingAnchor().constraintEqualToAnchor_constant_(holder.leadingAnchor(), 9.0),
        field.trailingAnchor().constraintEqualToAnchor_constant_(holder.trailingAnchor(), -9.0),
    ])
    box.setContentView_(holder)
    nsui.pin(holder, box)
    return box, field


def _engine_summary():
    cfg = config.load()
    if cfg["engine"] == "local":
        return f"Local · {cfg['local_model_size']}"
    model_name = (cfg.get("model") or "").split("/")[-1] or "OpenRouter"
    return f"Cloud · {model_name}"


def _hero_card():
    global _engine_pill_label

    card = nsui.anchor(
        aurora.AuroraBackgroundView.alloc().initWithCornerRadius_opacity_(
            theme.CARD_CORNER_RADIUS, 0.17
        )
    )

    badge = nsui.anchor(
        aurora.AuroraIconBadge.alloc().initWithImagePath_size_cornerRadius_(
            resource_path("logos/lite-whisper-no-bg-white.png"),
            HERO_ICON_SIZE,
            14.0,
        )
    )
    card.addSubview_(badge)

    name = nsui.label("LiteWhisper", size=17.0, weight=NSFontWeightBold)
    tagline = nsui.secondary(
        "Press Option + Space, speak, and watch it appear in any app.",
        size=12.0,
        multiline=True,
    )

    engine_pill, _engine_pill_label = _pill(_engine_summary(), tint=theme.AURORA_INDIGO)
    shortcut_pill, _ = _pill("\u2325 Space to dictate")
    pills = nsui.hstack_control([engine_pill, shortcut_pill], spacing=8.0)

    text_col = nsui.vstack([name, tagline, pills], spacing=5.0)
    card.addSubview_(text_col)

    nsui.activate([
        badge.leadingAnchor().constraintEqualToAnchor_constant_(card.leadingAnchor(), 18.0),
        badge.centerYAnchor().constraintEqualToAnchor_(card.centerYAnchor()),
        text_col.leadingAnchor().constraintEqualToAnchor_constant_(
            badge.trailingAnchor(), 16.0
        ),
        text_col.trailingAnchor().constraintEqualToAnchor_constant_(
            card.trailingAnchor(), -18.0
        ),
        text_col.topAnchor().constraintEqualToAnchor_constant_(card.topAnchor(), 16.0),
        text_col.bottomAnchor().constraintEqualToAnchor_constant_(card.bottomAnchor(), -16.0),
    ])
    return card


def _symbol_view(name, tint, size=14.0):
    view = nsui.anchor(NSImageView.alloc().init())
    img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, name)
    if img is not None:
        cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_(
            size, NSFontWeightSemibold
        )
        img = img.imageWithSymbolConfiguration_(cfg)
        img.setTemplate_(True)
        view.setImage_(img)
    view.setContentTintColor_(tint)
    nsui.activate([
        view.widthAnchor().constraintEqualToConstant_(size + 4.0),
        view.heightAnchor().constraintEqualToConstant_(size + 4.0),
    ])
    return view


def _metric_card(key, title, symbol, tint):
    box = nsui.anchor(NSBox.alloc().init())
    box.setBoxType_(NSBoxCustom)
    box.setTitlePosition_(NSNoTitle)
    box.setBorderWidth_(1.0)
    box.setBorderColor_(NSColor.separatorColor().colorWithAlphaComponent_(0.35))
    box.setCornerRadius_(theme.GROUP_CORNER_RADIUS)
    box.setFillColor_(theme.GROUP_FILL)
    box.setContentViewMargins_((0.0, 0.0))

    content = nsui.anchor(NSView.alloc().init())
    icon = _symbol_view(symbol, tint, size=13.0)
    title_field = nsui.secondary(title, size=11.5)
    header = nsui.hstack_control([icon, title_field], spacing=6.0)

    value = nsui.label("0", size=22.0, weight=NSFontWeightSemibold)
    value.setFont_(NSFont.monospacedDigitSystemFontOfSize_weight_(22.0, NSFontWeightSemibold))
    _metric_labels[key] = value

    content.addSubview_(header)
    content.addSubview_(value)
    nsui.activate([
        header.topAnchor().constraintEqualToAnchor_constant_(content.topAnchor(), 12.0),
        header.leadingAnchor().constraintEqualToAnchor_constant_(content.leadingAnchor(), 14.0),
        header.trailingAnchor().constraintLessThanOrEqualToAnchor_constant_(
            content.trailingAnchor(), -14.0
        ),
        value.topAnchor().constraintEqualToAnchor_constant_(header.bottomAnchor(), 6.0),
        value.leadingAnchor().constraintEqualToAnchor_(header.leadingAnchor()),
        value.trailingAnchor().constraintEqualToAnchor_constant_(content.trailingAnchor(), -14.0),
        value.bottomAnchor().constraintEqualToAnchor_constant_(content.bottomAnchor(), -12.0),
    ])

    box.setContentView_(content)
    nsui.pin(content, box)
    return box


def _metric_row(left_card, right_card):
    holder = nsui.anchor(NSView.alloc().init())
    holder.addSubview_(left_card)
    holder.addSubview_(right_card)
    nsui.activate([
        left_card.topAnchor().constraintEqualToAnchor_(holder.topAnchor()),
        left_card.bottomAnchor().constraintEqualToAnchor_(holder.bottomAnchor()),
        left_card.leadingAnchor().constraintEqualToAnchor_(holder.leadingAnchor()),
        right_card.topAnchor().constraintEqualToAnchor_(holder.topAnchor()),
        right_card.bottomAnchor().constraintEqualToAnchor_(holder.bottomAnchor()),
        right_card.trailingAnchor().constraintEqualToAnchor_(holder.trailingAnchor()),
        right_card.leadingAnchor().constraintEqualToAnchor_constant_(
            left_card.trailingAnchor(), 10.0
        ),
        left_card.widthAnchor().constraintEqualToAnchor_(right_card.widthAnchor()),
    ])
    return holder


def _guide_row(symbol, tint, title, subtitle):
    row = nsui.anchor(NSView.alloc().init())
    icon = _symbol_view(symbol, tint, size=14.0)
    title_lbl = nsui.label(title, size=13.0, weight=NSFontWeightMedium)
    sub_lbl = nsui.secondary(subtitle, size=11.0, multiline=True)
    text_col = nsui.vstack([title_lbl, sub_lbl], spacing=2.0)

    row.addSubview_(icon)
    row.addSubview_(text_col)
    nsui.activate([
        row.heightAnchor().constraintGreaterThanOrEqualToConstant_(theme.ROW_HEIGHT),
        icon.leadingAnchor().constraintEqualToAnchor_constant_(
            row.leadingAnchor(), theme.ROW_INSET
        ),
        icon.centerYAnchor().constraintEqualToAnchor_(row.centerYAnchor()),
        text_col.leadingAnchor().constraintEqualToAnchor_constant_(
            icon.trailingAnchor(), 12.0
        ),
        text_col.trailingAnchor().constraintEqualToAnchor_constant_(
            row.trailingAnchor(), -theme.ROW_INSET
        ),
        text_col.topAnchor().constraintEqualToAnchor_constant_(
            row.topAnchor(), theme.ROW_PAD_Y
        ),
        text_col.bottomAnchor().constraintEqualToAnchor_constant_(
            row.bottomAnchor(), -theme.ROW_PAD_Y
        ),
    ])
    return row


def refresh_home():
    if _engine_pill_label is not None:
        _engine_pill_label.setStringValue_(_engine_summary())
    if not _metric_labels:
        return
    stats = history.stats()
    _metric_labels["count"].setStringValue_(f"{stats['total_count']:,}")
    _metric_labels["words"].setStringValue_(f"{stats['total_words']:,}")
    _metric_labels["wpm"].setStringValue_(f"{stats['avg_wpm']} wpm")
    _metric_labels["cost"].setStringValue_(f"${stats['total_cost']:.4f}")


def build():
    _metric_labels.clear()

    metrics_section = nsui.vstack([
        nsui.heading("Overview"),
        _metric_row(
            _metric_card("count", "Transcriptions", "waveform", theme.AURORA_CYAN),
            _metric_card("words", "Total Words", "text.alignleft", NSColor.systemBlueColor()),
        ),
        _metric_row(
            _metric_card("wpm", "Average Speed", "bolt.fill", theme.AURORA_PURPLE),
            _metric_card("cost", "Total Cost", "dollarsign.circle.fill", theme.AURORA_PINK),
        ),
    ], spacing=10.0)

    getting_started = nsui.section("Quick Start", [
        _guide_row(
            "mic.fill",
            theme.AURORA_PINK,
            "Dictate anywhere",
            "Press \u2325 Space to start speaking, press again to paste, or hit Esc to cancel.",
        ),
        _guide_row(
            "checkmark.shield.fill",
            theme.SUCCESS,
            "Grant macOS permissions",
            "Enable Accessibility, Input Monitoring, and Microphone in order under Permissions.",
        ),
        _guide_row(
            "cpu",
            theme.AURORA_INDIGO,
            "Choose Cloud or Offline Local",
            "Use OpenRouter for cloud models or download faster-whisper models for 100% offline use.",
        ),
        _guide_row(
            "doc.text.magnifyingglass",
            theme.AURORA_CYAN,
            "Transcribe recordings",
            "Drop any audio file onto Transcribe File to generate a clean transcript of any length.",
        ),
    ])

    refresh_home()

    return nsui.scroll_page([
        _hero_card(),
        metrics_section,
        getting_started,
    ])
