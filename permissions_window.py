from AppKit import (
    NSBox,
    NSBoxCustom,
    NSFontWeightSemibold,
    NSImage,
    NSImageSymbolConfiguration,
    NSImageView,
    NSNoTitle,
    NSView,
)

import nsui
import permissions
import theme

BADGE = 16.0

# The order matters: macOS will not surface the Input Monitoring prompt
# until Accessibility is already granted, so the rows are numbered and the
# subtitles say so explicitly.
_STEP_HINTS = {
    "accessibility": "Needed to capture the hotkey and paste text. Grant this one first.",
    "input_monitoring": "Stops Option + Space from leaking into the app underneath.",
    "microphone": "Needed to record your voice.",
}

_rows = {}  # key -> (image_view, status_label)
_banner_box = None
_banner_icon = None
_banner_title = None
_banner_subtitle = None


def _status_badge():
    view = nsui.anchor(NSImageView.alloc().init())
    nsui.activate([
        view.widthAnchor().constraintEqualToConstant_(BADGE),
        view.heightAnchor().constraintEqualToConstant_(BADGE),
    ])
    return view


def _build_banner():
    global _banner_box, _banner_icon, _banner_title, _banner_subtitle

    box = nsui.anchor(NSBox.alloc().init())
    box.setBoxType_(NSBoxCustom)
    box.setTitlePosition_(NSNoTitle)
    box.setBorderWidth_(1.0)
    box.setCornerRadius_(theme.GROUP_CORNER_RADIUS)
    box.setContentViewMargins_((0.0, 0.0))

    content = nsui.anchor(NSView.alloc().init())
    icon = nsui.anchor(NSImageView.alloc().init())
    nsui.activate([
        icon.widthAnchor().constraintEqualToConstant_(24.0),
        icon.heightAnchor().constraintEqualToConstant_(24.0),
    ])
    title = nsui.label("", size=13.5, weight=NSFontWeightSemibold)
    subtitle = nsui.secondary("", size=11.5, multiline=True)
    text_col = nsui.vstack([title, subtitle], spacing=2.0)

    content.addSubview_(icon)
    content.addSubview_(text_col)
    nsui.activate([
        icon.leadingAnchor().constraintEqualToAnchor_constant_(content.leadingAnchor(), 14.0),
        icon.centerYAnchor().constraintEqualToAnchor_(content.centerYAnchor()),
        text_col.leadingAnchor().constraintEqualToAnchor_constant_(icon.trailingAnchor(), 12.0),
        text_col.trailingAnchor().constraintEqualToAnchor_constant_(content.trailingAnchor(), -14.0),
        text_col.topAnchor().constraintEqualToAnchor_constant_(content.topAnchor(), 12.0),
        text_col.bottomAnchor().constraintEqualToAnchor_constant_(content.bottomAnchor(), -12.0),
    ])

    box.setContentView_(content)
    nsui.pin(content, box)

    _banner_box = box
    _banner_icon = icon
    _banner_title = title
    _banner_subtitle = subtitle
    return box


def build_permissions_page():
    _rows.clear()
    rows = []
    for i, key in enumerate(permissions.status().keys(), start=1):
        badge = _status_badge()
        status = nsui.secondary("", size=11.0)
        nsui.activate([status.widthAnchor().constraintEqualToConstant_(72.0)])
        open_button = nsui.button("Open in Settings", lambda k=key: permissions.open_settings(k))
        nsui.activate([open_button.widthAnchor().constraintEqualToConstant_(122.0)])

        name, _granted = permissions.status()[key]
        rows.append(nsui.row(
            f"{i}. {name}",
            nsui.hstack_control([badge, status, open_button]),
            subtitle=_STEP_HINTS.get(key),
        ))
        _rows[key] = (badge, status)

    actions = nsui.anchor(NSView.alloc().init())
    buttons = nsui.hstack_control([
        nsui.button("Refresh Status", refresh_permissions),
        nsui.button("Reset Permissions", permissions.reset_all_and_relaunch),
        nsui.button("Restart App", permissions.relaunch),
    ])
    actions.addSubview_(buttons)
    nsui.activate([
        buttons.leadingAnchor().constraintEqualToAnchor_(actions.leadingAnchor()),
        buttons.trailingAnchor().constraintLessThanOrEqualToAnchor_(actions.trailingAnchor()),
        buttons.topAnchor().constraintEqualToAnchor_(actions.topAnchor()),
        buttons.bottomAnchor().constraintEqualToAnchor_(actions.bottomAnchor()),
    ])

    return nsui.scroll_page([
        _build_banner(),
        nsui.section(
            "Required Permissions",
            rows,
            footer="Grant them in the order above; each step depends on the one before it.",
        ),
        actions,
    ])


def refresh_permissions():
    statuses = permissions.status()
    granted_count = 0

    for key, (name, granted) in statuses.items():
        if granted:
            granted_count += 1
        if key not in _rows:
            continue
        badge, status = _rows[key]
        symbol = "checkmark.circle.fill" if granted else "exclamationmark.circle.fill"
        image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, name)
        if image is not None:
            image.setTemplate_(True)
            badge.setImage_(image)
        badge.setContentTintColor_(theme.SUCCESS if granted else theme.DANGER)
        status.setStringValue_("Granted" if granted else "Not granted")
        status.setTextColor_(theme.SUCCESS if granted else theme.TEXT_SECONDARY)

    if _banner_box is not None:
        all_ok = granted_count == len(statuses)
        accent = theme.SUCCESS if all_ok else theme.WARNING
        _banner_box.setFillColor_(accent.colorWithAlphaComponent_(0.12))
        _banner_box.setBorderColor_(accent.colorWithAlphaComponent_(0.30))

        sym_name = "checkmark.seal.fill" if all_ok else "exclamationmark.triangle.fill"
        sym = NSImage.imageWithSystemSymbolName_accessibilityDescription_(sym_name, "Status")
        if sym is not None:
            cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_(
                20.0, NSFontWeightSemibold
            )
            sym = sym.imageWithSymbolConfiguration_(cfg)
            sym.setTemplate_(True)
            _banner_icon.setImage_(sym)
        _banner_icon.setContentTintColor_(accent)

        if all_ok:
            _banner_title.setStringValue_("All permissions granted")
            _banner_subtitle.setStringValue_(
                "LiteWhisper is ready to capture hotkeys, record audio, and paste anywhere."
            )
        else:
            missing = len(statuses) - granted_count
            _banner_title.setStringValue_(
                f"Setup needed — {missing} of {len(statuses)} remaining"
            )
            _banner_subtitle.setStringValue_(
                "Grant the remaining permissions below in numbered order, then click Refresh Status."
            )
