import objc
from AppKit import (
    NSBezierPath,
    NSColor,
    NSFontWeightSemibold,
    NSGradient,
    NSImage,
    NSImageSymbolConfiguration,
    NSMakeRect,
)
from Foundation import NSObject

_handlers = []  # keeps control targets alive for the process lifetime


class ButtonTarget(NSObject):
    def initWithCallback_(self, callback):
        self = objc.super(ButtonTarget, self).init()
        if self is None:
            return None
        self._callback = callback
        return self

    def clicked_(self, sender):
        self._callback(sender)


def keep_alive(target):
    """Prevents a PyObjC target object from being garbage-collected once its
    Python reference goes out of scope (AppKit holds targets weakly)."""
    _handlers.append(target)


class WindowCloseObserver(NSObject):
    """A minimal NSWindowDelegate that only cares about windowWillClose:.

    Shared by any window that wants a callback when it closes — e.g. to
    drop out of app_activation's open-window set — without every such
    window needing its own delegate class.
    """

    def initWithCallback_(self, callback):
        self = objc.super(WindowCloseObserver, self).init()
        if self is None:
            return None
        self._callback = callback
        return self

    def windowWillClose_(self, notification):
        self._callback()


def compose_badge_image(symbol_name, tint_color, size=20):
    """A rounded-square icon badge styled like macOS 26 System Settings:
    a subtly shaded tinted squircle carrying a crisp white SF Symbol glyph.

    Returned flat as an NSImage so `NSTableCellView.imageView` lays it out
    natively in the source list and looks balanced in both Light and Dark mode.
    """
    symbol = NSImage.imageWithSystemSymbolName_accessibilityDescription_(
        symbol_name, symbol_name
    )
    if symbol is not None:
        cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_(
            size * 0.56, NSFontWeightSemibold
        ).configurationByApplyingConfiguration_(
            NSImageSymbolConfiguration.configurationWithHierarchicalColor_(
                NSColor.whiteColor()
            )
        )
        symbol = symbol.imageWithSymbolConfiguration_(cfg)

    def draw(rect):
        radius = rect.size.width * 0.26
        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            rect, radius, radius
        )
        top = tint_color.blendedColorWithFraction_ofColor_(0.18, NSColor.whiteColor()) or tint_color
        bottom = tint_color.blendedColorWithFraction_ofColor_(0.16, NSColor.blackColor()) or tint_color
        grad = NSGradient.alloc().initWithStartingColor_endingColor_(top, bottom)
        if grad is not None:
            grad.drawInBezierPath_angle_(path, -90.0)
        else:
            tint_color.setFill()
            path.fill()

        # Subtle inner top highlight for a liquid-glass sheen.
        NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.22).setStroke()
        path.setLineWidth_(0.75)
        path.stroke()

        if symbol is not None:
            sym_size = symbol.size()
            max_dim = rect.size.width * 0.64
            scale = min(max_dim / max(1.0, sym_size.width), max_dim / max(1.0, sym_size.height))
            dw = sym_size.width * scale
            dh = sym_size.height * scale
            dx = (rect.size.width - dw) / 2.0
            dy = (rect.size.height - dh) / 2.0
            symbol.drawInRect_(NSMakeRect(dx, dy, dw, dh))
        return True

    return NSImage.imageWithSize_flipped_drawingHandler_((size, size), False, draw)
