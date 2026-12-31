"""Soft drop shadows for the floating panels.

The Liquid Glass view (`NSGlassEffectView`) clips its own layer to its rounded
corners, so a shadow attached to it is cut away. AppKit's view-level
`setShadow:` follows the view's *square* bounds instead, which is why the
previous versions showed a dark, boxy halo that stopped abruptly: the blur was
also wider than the transparent slack reserved around the panel, so the window
edge clipped the tail of the shadow.

Both panels therefore get one or more transparent shadow views placed behind
the glass. Each is a plain layer whose only job is to cast a rounded-rect
shadow, and the panels reserve `padding()` points of slack — comfortably more
than the widest blur — so nothing is ever cut off at the window edge.
"""

import objc
from AppKit import NSColor, NSView
from Quartz import CGPathCreateWithRoundedRect, CGRectMake

# (blur radius, opacity, y offset). Two layers, the way macOS composes its own
# floating shadows: a tight contact shadow that grounds the panel, and a wide,
# faint ambient one that gives it lift. A single strong, tight shadow is
# exactly what reads as a dark ring with a visible outer edge.
LAYERS = (
    (3.0, 0.12, -1.0),
    (14.0, 0.16, -3.0),
)


def padding(extra=6.0):
    """Transparent slack a panel needs around its visible box.

    A layer's blur reaches roughly twice its shadow radius, plus the offset,
    so the old 14–18pt slack clipped the tail of the blur. Keep this in sync
    with LAYERS: it is derived from them so widening the shadow can never
    reintroduce the hard cut.
    """
    return max(radius * 2.0 + abs(offset) for radius, _, offset in LAYERS) + extra


class ShadowView(NSView):
    """A transparent view that casts one layer of a panel's drop shadow."""

    def initWithFrame_cornerRadius_spec_(self, frame, corner_radius, spec):
        self = objc.super(ShadowView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._corner_radius = corner_radius
        self._spec = spec
        self.setWantsLayer_(True)
        return self

    def viewDidMoveToWindow(self):
        objc.super(ShadowView, self).viewDidMoveToWindow()
        # AppKit installs its own backing layer when the view is parented,
        # which can reset shadow properties set before that point; apply
        # once the view is actually in a window.
        self._apply()

    @objc.python_method
    def _apply(self):
        layer = self.layer()
        if layer is None:
            return
        radius, opacity, offset = self._spec
        layer.setMasksToBounds_(False)
        layer.setShadowColor_(NSColor.blackColor().CGColor())
        layer.setShadowOpacity_(opacity)
        layer.setShadowRadius_(radius)
        layer.setShadowOffset_((0.0, offset))
        layer.setShadowPath_(
            CGPathCreateWithRoundedRect(
                CGRectMake(0.0, 0.0, self.bounds().size.width, self.bounds().size.height),
                self._corner_radius,
                self._corner_radius,
                None,
            )
        )


def shadow_views(frame, corner_radius):
    """Shadow views for one panel, widest first (back to front)."""
    return [
        ShadowView.alloc().initWithFrame_cornerRadius_spec_(
            frame, corner_radius, spec
        )
        for spec in sorted(LAYERS, key=lambda spec: spec[0], reverse=True)
    ]
