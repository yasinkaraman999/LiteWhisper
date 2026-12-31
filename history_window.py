from datetime import date, datetime

import objc
from AppKit import (
    NSAlert,
    NSAlertFirstButtonReturn,
    NSAlertStyleWarning,
    NSBox,
    NSBoxCustom,
    NSButton,
    NSColor,
    NSFontWeightSemibold,
    NSImage,
    NSMakePoint,
    NSNoTitle,
    NSPopUpButton,
    NSSearchField,
    NSSegmentedControl,
    NSSegmentStyleRounded,
    NSSegmentSwitchTrackingSelectOne,
    NSTextAlignmentCenter,
    NSTimer,
    NSTrackingActiveInKeyWindow,
    NSTrackingArea,
    NSTrackingInVisibleRect,
    NSTrackingMouseEnteredAndExited,
    NSView,
)
from Foundation import NSObject

import history
import nsui
import output
import theme
from ui_helpers import ButtonTarget, keep_alive

BUBBLE_GAP = 8.0

CHIP_RADIUS = 9.0
COPY_BUTTON_SIZE = 22.0
COPY_FEEDBACK_SECONDS = 1.2

MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

PAGE_SIZES = [10, 30, 50, 100]
DEFAULT_PAGE_SIZE = 30
PAGE_BUTTON_WINDOW = 5

_body = None
_scroll = None
_search_field = None
_summary_label = None
_clear_button = None
_search_query = ""
_page = 1
_page_size = DEFAULT_PAGE_SIZE
# Holds ButtonTargets for the currently displayed page only — cleared on every
# refresh_history() so old BubbleView hierarchies are released instead of
# accumulating forever in ui_helpers._handlers.
_page_targets = []


class _SearchTarget(NSObject):
    def searchChanged_(self, sender):
        global _search_query, _page
        _search_query = str(sender.stringValue()).strip().lower()
        _page = 1
        refresh_history()
        _scroll_to_top()


def build_history_page():
    global _body, _scroll, _search_field, _summary_label, _clear_button

    container = nsui.anchor(NSView.alloc().init())

    top_bar = nsui.anchor(NSView.alloc().init())

    _summary_label = nsui.label("0 entries", size=13.0, weight=NSFontWeightSemibold)
    _clear_button = nsui.button("Clear History", _on_clear)

    header_row = nsui.anchor(NSView.alloc().init())
    header_row.addSubview_(_summary_label)
    header_row.addSubview_(_clear_button)
    nsui.activate([
        _summary_label.leadingAnchor().constraintEqualToAnchor_(header_row.leadingAnchor()),
        _summary_label.centerYAnchor().constraintEqualToAnchor_(header_row.centerYAnchor()),
        _clear_button.trailingAnchor().constraintEqualToAnchor_(header_row.trailingAnchor()),
        _clear_button.topAnchor().constraintEqualToAnchor_(header_row.topAnchor()),
        _clear_button.bottomAnchor().constraintEqualToAnchor_(header_row.bottomAnchor()),
        _clear_button.leadingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(
            _summary_label.trailingAnchor(), 12.0
        ),
    ])

    _search_field = nsui.anchor(NSSearchField.alloc().init())
    _search_field.setPlaceholderString_("Search transcriptions…")
    _search_field.setSendsWholeSearchString_(False)
    _search_field.setSendsSearchStringImmediately_(True)
    search_target = _SearchTarget.alloc().init()
    keep_alive(search_target)
    _search_field.setTarget_(search_target)
    _search_field.setAction_("searchChanged:")

    top_bar.addSubview_(header_row)
    top_bar.addSubview_(_search_field)
    nsui.activate([
        header_row.topAnchor().constraintEqualToAnchor_constant_(
            top_bar.topAnchor(), theme.PAGE_INSET
        ),
        header_row.leadingAnchor().constraintEqualToAnchor_constant_(
            top_bar.leadingAnchor(), theme.PAGE_INSET
        ),
        header_row.trailingAnchor().constraintEqualToAnchor_constant_(
            top_bar.trailingAnchor(), -theme.PAGE_INSET
        ),
        _search_field.topAnchor().constraintEqualToAnchor_constant_(
            header_row.bottomAnchor(), 10.0
        ),
        _search_field.leadingAnchor().constraintEqualToAnchor_constant_(
            top_bar.leadingAnchor(), theme.PAGE_INSET
        ),
        _search_field.trailingAnchor().constraintEqualToAnchor_constant_(
            top_bar.trailingAnchor(), -theme.PAGE_INSET
        ),
        _search_field.bottomAnchor().constraintEqualToAnchor_constant_(
            top_bar.bottomAnchor(), -8.0
        ),
    ])

    _scroll, _body = nsui.scroll_body([], spacing=BUBBLE_GAP)
    container.addSubview_(top_bar)
    container.addSubview_(_scroll)

    guide = container.safeAreaLayoutGuide()
    nsui.activate([
        top_bar.topAnchor().constraintEqualToAnchor_(guide.topAnchor()),
        top_bar.leadingAnchor().constraintEqualToAnchor_(container.leadingAnchor()),
        top_bar.trailingAnchor().constraintEqualToAnchor_(container.trailingAnchor()),
        _scroll.topAnchor().constraintEqualToAnchor_(top_bar.bottomAnchor()),
        _scroll.leadingAnchor().constraintEqualToAnchor_(container.leadingAnchor()),
        _scroll.trailingAnchor().constraintEqualToAnchor_(container.trailingAnchor()),
        _scroll.bottomAnchor().constraintEqualToAnchor_(container.bottomAnchor()),
    ])
    return container


def _scroll_to_top():
    if _scroll is None:
        return
    clip = _scroll.contentView()
    clip.scrollToPoint_(NSMakePoint(0.0, 0.0))
    _scroll.reflectScrolledClipView_(clip)


def _parse(raw):
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _day_title(when):
    if when is None:
        return "Unknown date"
    today = date.today()
    delta = (today - when.date()).days
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Yesterday"
    return f"{MONTHS[when.month - 1]} {when.day}, {when.year}"


def _meta_text(entry, when):
    parts = []
    if entry.get("model"):
        parts.append(entry["model"])
    usage = entry.get("usage") or {}
    if "cost" in usage:
        parts.append(f"${usage['cost']:.5f}")
    if "seconds" in usage:
        parts.append(f"{usage['seconds']}s")
    if "total_tokens" in usage:
        n = usage["total_tokens"]
        parts.append(f"{n} token" if n == 1 else f"{n} tokens")
    if when is not None:
        parts.append(when.strftime("%H:%M"))
    return " · ".join(parts)


class BubbleView(NSView):
    """A transcription bubble that reveals a copy button while the pointer is over it."""

    @objc.python_method
    def configure(self, text, copy_button):
        self._text = text
        self._copy_button = copy_button
        self._copy_button.setHidden_(True)

    def updateTrackingAreas(self):
        objc.super(BubbleView, self).updateTrackingAreas()
        for area in list(self.trackingAreas()):
            self.removeTrackingArea_(area)
        self.addTrackingArea_(
            NSTrackingArea.alloc().initWithRect_options_owner_userInfo_(
                self.bounds(),
                NSTrackingMouseEnteredAndExited
                | NSTrackingActiveInKeyWindow
                | NSTrackingInVisibleRect,
                self,
                None,
            )
        )

    def mouseEntered_(self, event):
        self._copy_button.setHidden_(False)

    def mouseExited_(self, event):
        self._copy_button.setHidden_(True)

    @objc.python_method
    def copy_text(self):
        output.copy(self._text)
        self._show_copied()

    @objc.python_method
    def _show_copied(self):
        self._set_symbol("checkmark")
        self._copy_button.setContentTintColor_(theme.SUCCESS)
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            COPY_FEEDBACK_SECONDS, self, "restoreIcon:", None, False
        )

    def restoreIcon_(self, timer):
        self._set_symbol("doc.on.doc")
        self._copy_button.setContentTintColor_(theme.TEXT_SECONDARY)

    @objc.python_method
    def _set_symbol(self, name):
        self._copy_button.setImage_(
            NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, "Copy")
        )


def _copy_button():
    button = nsui.anchor(NSButton.alloc().init())
    button.setImage_(
        NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            "doc.on.doc", "Copy"
        )
    )
    button.setBordered_(False)
    button.setToolTip_("Copy text")
    button.setContentTintColor_(theme.TEXT_SECONDARY)
    nsui.activate([
        button.widthAnchor().constraintEqualToConstant_(COPY_BUTTON_SIZE),
        button.heightAnchor().constraintEqualToConstant_(COPY_BUTTON_SIZE),
    ])
    return button


def _bubble(entry):
    """One transcription, drawn as a full-width Aurora-tinted glass bubble."""
    when = _parse(entry["timestamp"])

    box = nsui.bubble(
        entry["text"],
        meta=_meta_text(entry, when),
        tint=theme.AURORA_INDIGO.colorWithAlphaComponent_(0.13),
        border_color=theme.AURORA_INDIGO.colorWithAlphaComponent_(0.24),
        trailing_gutter=COPY_BUTTON_SIZE,
    )

    copy_button = _copy_button()

    row = nsui.anchor(BubbleView.alloc().init())
    row.addSubview_(box)
    row.addSubview_(copy_button)
    row.configure(entry["text"], copy_button)

    target = ButtonTarget.alloc().initWithCallback_(lambda _sender, r=row: r.copy_text())
    _page_targets.append(target)
    copy_button.setTarget_(target)
    copy_button.setAction_("clicked:")

    nsui.activate([
        box.topAnchor().constraintEqualToAnchor_(row.topAnchor()),
        box.bottomAnchor().constraintEqualToAnchor_(row.bottomAnchor()),
        box.leadingAnchor().constraintEqualToAnchor_(row.leadingAnchor()),
        box.trailingAnchor().constraintEqualToAnchor_(row.trailingAnchor()),
        copy_button.topAnchor().constraintEqualToAnchor_constant_(box.topAnchor(), 6.0),
        copy_button.trailingAnchor().constraintEqualToAnchor_constant_(
            box.trailingAnchor(), -6.0
        ),
    ])
    return row


def _date_chip(title):
    """The centred day marker between groups of bubbles."""
    label = nsui.secondary(title, size=10.5)
    label.setAlignment_(NSTextAlignmentCenter)

    box = nsui.anchor(NSBox.alloc().init())
    box.setBoxType_(NSBoxCustom)
    box.setTitlePosition_(NSNoTitle)
    box.setBorderWidth_(1.0)
    box.setBorderColor_(NSColor.separatorColor().colorWithAlphaComponent_(0.25))
    box.setCornerRadius_(CHIP_RADIUS)
    box.setFillColor_(theme.GROUP_FILL)
    box.setContentViewMargins_((0.0, 0.0))

    holder = nsui.anchor(NSView.alloc().init())
    holder.addSubview_(label)
    nsui.activate([
        label.topAnchor().constraintEqualToAnchor_constant_(holder.topAnchor(), 3.0),
        label.bottomAnchor().constraintEqualToAnchor_constant_(holder.bottomAnchor(), -3.0),
        label.leadingAnchor().constraintEqualToAnchor_constant_(holder.leadingAnchor(), 10.0),
        label.trailingAnchor().constraintEqualToAnchor_constant_(holder.trailingAnchor(), -10.0),
    ])
    box.setContentView_(holder)
    nsui.pin(holder, box)

    row = nsui.anchor(NSView.alloc().init())
    row.addSubview_(box)
    nsui.activate([
        box.topAnchor().constraintEqualToAnchor_constant_(row.topAnchor(), 6.0),
        box.bottomAnchor().constraintEqualToAnchor_constant_(row.bottomAnchor(), -2.0),
        box.centerXAnchor().constraintEqualToAnchor_(row.centerXAnchor()),
    ])
    return row


def _page_count(total):
    return max(1, (total + _page_size - 1) // _page_size)


def _go_to_page(page):
    global _page
    _page = page
    refresh_history()
    _scroll_to_top()


def _on_page_size_changed(popup):
    global _page, _page_size
    try:
        _page_size = int(popup.titleOfSelectedItem())
    except (TypeError, ValueError):
        return
    _page = 1
    refresh_history()
    _scroll_to_top()


def _size_popup():
    popup = nsui.anchor(NSPopUpButton.alloc().init())
    popup.setPullsDown_(False)
    popup.addItemsWithTitles_([str(size) for size in PAGE_SIZES])
    popup.selectItemWithTitle_(str(_page_size))
    target = ButtonTarget.alloc().initWithCallback_(
        lambda sender: _on_page_size_changed(sender)
    )
    _page_targets.append(target)
    popup.setTarget_(target)
    popup.setAction_("clicked:")
    return popup


def _pager(page, pages, total):
    """Footer: page size on the left, page numbers in the middle, range on the right."""
    view = nsui.anchor(NSView.alloc().init())

    left = nsui.hstack_control([nsui.secondary("Show", size=11.0), _size_popup()])

    first = max(1, min(page - PAGE_BUTTON_WINDOW // 2, pages - PAGE_BUTTON_WINDOW + 1))
    last = min(pages, first + PAGE_BUTTON_WINDOW - 1)

    previous = nsui.button(
        "\u2039", lambda: _go_to_page(page - 1), retain=_page_targets.append
    )
    previous.setEnabled_(page > 1)
    following = nsui.button(
        "\u203a", lambda: _go_to_page(page + 1), retain=_page_targets.append
    )
    following.setEnabled_(page < pages)

    segments = nsui.anchor(NSSegmentedControl.alloc().init())
    segments.setSegmentCount_(last - first + 1)
    for offset, number in enumerate(range(first, last + 1)):
        segments.setLabel_forSegment_(str(number), offset)
    segments.setSegmentStyle_(NSSegmentStyleRounded)
    segments.setTrackingMode_(NSSegmentSwitchTrackingSelectOne)
    segments.setSelectedSegment_(page - first)
    target = ButtonTarget.alloc().initWithCallback_(
        lambda sender: _go_to_page(first + sender.selectedSegment())
    )
    _page_targets.append(target)
    segments.setTarget_(target)
    segments.setAction_("clicked:")

    center = nsui.hstack_control([previous, segments, following], spacing=6.0)

    start = (page - 1) * _page_size + 1
    end = min(page * _page_size, total)
    right = nsui.secondary(f"{start}\u2013{end} of {total}", size=11.0)

    view.addSubview_(left)
    view.addSubview_(center)
    view.addSubview_(right)
    nsui.activate([
        left.leadingAnchor().constraintEqualToAnchor_(view.leadingAnchor()),
        left.centerYAnchor().constraintEqualToAnchor_(view.centerYAnchor()),
        center.centerXAnchor().constraintEqualToAnchor_(view.centerXAnchor()),
        center.centerYAnchor().constraintEqualToAnchor_(view.centerYAnchor()),
        center.leadingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(
            left.trailingAnchor(), 12.0
        ),
        right.trailingAnchor().constraintEqualToAnchor_(view.trailingAnchor()),
        right.centerYAnchor().constraintEqualToAnchor_(view.centerYAnchor()),
        right.leadingAnchor().constraintGreaterThanOrEqualToAnchor_constant_(
            center.trailingAnchor(), 12.0
        ),
        view.topAnchor().constraintEqualToAnchor_(center.topAnchor()),
        view.bottomAnchor().constraintEqualToAnchor_(center.bottomAnchor()),
    ])
    return view


def _on_clear():
    global _page
    alert = NSAlert.alloc().init()
    alert.setAlertStyle_(NSAlertStyleWarning)
    alert.setMessageText_("Clear all history?")
    alert.setInformativeText_(
        "Every saved transcription is permanently deleted. This cannot be undone."
    )
    alert.addButtonWithTitle_("Delete")
    alert.addButtonWithTitle_("Cancel")
    alert.buttons()[1].setKeyEquivalent_("\033")

    if alert.runModal() != NSAlertFirstButtonReturn:
        return

    history.clear()
    _page = 1
    refresh_history()


def _empty_state(filtered=False):
    if filtered:
        return nsui.section(None, [
            nsui.row(
                "No matching transcriptions",
                subtitle="Try a different search term or clear the search field.",
            )
        ])
    return nsui.section(None, [
        nsui.row(
            "No transcriptions yet",
            subtitle="Press Option + Space and speak; your transcriptions collect here.",
        )
    ])


def refresh_history():
    global _page
    if _body is None:
        return

    _page_targets.clear()
    all_entries = list(reversed(history.load()))
    total_cost = sum((e.get("usage") or {}).get("cost", 0.0) for e in all_entries)

    if _search_query:
        entries = [
            e for e in all_entries
            if _search_query in (e.get("text") or "").lower()
            or _search_query in (e.get("model") or "").lower()
        ]
    else:
        entries = all_entries

    if _summary_label is not None:
        if _search_query:
            _summary_label.setStringValue_(
                f"{len(entries)} of {len(all_entries)} entries · ${total_cost:.4f}"
            )
        else:
            _summary_label.setStringValue_(
                f"{len(all_entries)} entries · ${total_cost:.4f}"
            )
    if _clear_button is not None:
        _clear_button.setEnabled_(bool(all_entries))

    if not entries:
        nsui.set_arranged(_body, [_empty_state(filtered=bool(_search_query))])
        return

    pages = _page_count(len(entries))
    _page = max(1, min(_page, pages))
    start = (_page - 1) * _page_size
    page_entries = entries[start:start + _page_size]

    views = []
    current_day = None
    for entry in page_entries:
        when = _parse(entry["timestamp"])
        day = when.date() if when else None
        if day != current_day:
            views.append(_date_chip(_day_title(when)))
            current_day = day
        views.append(_bubble(entry))

    views.append(_pager(_page, pages, len(entries)))
    nsui.set_arranged(_body, views)
