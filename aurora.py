"""GPU-accelerated Apple Intelligence / Gemini Aurora visual primitives.

Built directly on Core Animation (`CAGradientLayer`, `CAShapeLayer`,
`CABasicAnimation`) so rotating aurora rims, ambient hero washes, and pulsing
indicators run smoothly on the GPU without Python redraw timers — and pause
automatically whenever a view is hidden or idle (0% idle CPU/GPU).
"""

import math

import objc
from AppKit import NSColor, NSImage, NSImageScaleProportionallyUpOrDown, NSImageView, NSView
from Quartz import (
    CABasicAnimation,
    CAGradientLayer,
    CALayer,
    CAMediaTimingFunction,
    CAShapeLayer,
    CATransaction,
    CGPathCreateWithRoundedRect,
    CGRectMake,
    kCAGradientLayerAxial,
    kCAGradientLayerConic,
    kCAMediaTimingFunctionEaseInEaseOut,
    kCAMediaTimingFunctionLinear,
)

# Apple Intelligence / Gemini Aurora palette (sRGB 0..1 tuples):
# Cyan -> Sky Blue -> Gemini Indigo -> Intelligence Violet -> Aurora Pink -> Rose
AURORA_STOPS = (
    (0.13, 0.83, 0.93),  # #22D3EE cyan
    (0.23, 0.51, 0.96),  # #3B82F6 electric blue
    (0.39, 0.40, 0.95),  # #6366F1 indigo
    (0.66, 0.33, 0.97),  # #A855F7 violet
    (0.93, 0.28, 0.60),  # #EC4899 aurora pink
    (0.98, 0.44, 0.52),  # #FB7185 soft rose
)

# Subtle cool-shifted stops for live dictation so batch vs live feel distinct.
AURORA_LIVE_STOPS = (
    (0.08, 0.87, 0.78),  # #14DEC7 mint-teal
    (0.13, 0.83, 0.93),  # #22D3EE cyan
    (0.23, 0.51, 0.96),  # #3B82F6 electric blue
    (0.55, 0.36, 0.96),  # #8B5CF6 violet
    (0.85, 0.27, 0.93),  # #D946EF fuchsia
)


def _cg_color(rgb, alpha=1.0):
    r, g, b = rgb
    return NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, alpha).CGColor()


def sample_ns_color(t, phase=0.0, alpha=1.0, stops=AURORA_STOPS):
    """Smoothly interpolates an NSColor along the cyclic Aurora palette."""
    n = len(stops)
    pos = ((t + phase) % 1.0) * n
    i0 = int(pos) % n
    i1 = (i0 + 1) % n
    frac = pos - math.floor(pos)
    # Smoothstep eases transitions between adjacent palette stops.
    frac = frac * frac * (3.0 - 2.0 * frac)
    r0, g0, b0 = stops[i0]
    r1, g1, b1 = stops[i1]
    return NSColor.colorWithSRGBRed_green_blue_alpha_(
        r0 + (r1 - r0) * frac,
        g0 + (g1 - g0) * frac,
        b0 + (b1 - b0) * frac,
        alpha,
    )


def _conic_colors(stops, alpha=1.0):
    # Repeat the first stop at the end so 360-degree conic rotation is seamless.
    return [_cg_color(c, alpha) for c in (*stops, stops[0])]


def _rotation_animation(duration):
    anim = CABasicAnimation.animationWithKeyPath_("transform.rotation.z")
    anim.setFromValue_(0.0)
    anim.setToValue_(math.pi * 2.0)
    anim.setDuration_(duration)
    anim.setRepeatCount_(float("inf"))
    anim.setTimingFunction_(
        CAMediaTimingFunction.functionWithName_(kCAMediaTimingFunctionLinear)
    )
    anim.setRemovedOnCompletion_(False)
    return anim


class AuroraBorderView(NSView):
    """A click-through, GPU-animated rotating Aurora rim + soft halo.

    Designed to sit around an `NSGlassEffectView` or card. Uses two masked
    layers (a soft wider halo + a crisp inner rim) so a rounded rectangle
    gains an Apple Intelligence / Gemini-style flowing gradient edge without
    any private APIs or CPU timers.
    """

    def initWithFrame_cornerRadius_lineWidth_(self, frame, corner_radius, line_width=2.0):
        self = objc.super(AuroraBorderView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._corner_radius = float(corner_radius)
        self._line_width = float(line_width)
        self._active = False
        self._speed = 4.5
        self._intensity = 1.0
        self._idle_opacity = 0.0
        self._stops = AURORA_STOPS

        self._built = False
        self._halo_host = None
        self._halo_grad = None
        self._halo_mask = None
        self._rim_host = None
        self._rim_grad = None
        self._rim_mask = None

        self.setWantsLayer_(True)
        return self

    def hitTest_(self, point):
        # Always click-through so dragging and buttons underneath keep working.
        return None

    def viewDidMoveToWindow(self):
        objc.super(AuroraBorderView, self).viewDidMoveToWindow()
        if self.window() is not None:
            self._ensure_layers()
            self._layout_layers()
            self._sync_animation()
        else:
            self._pause_animation()

    def layout(self):
        objc.super(AuroraBorderView, self).layout()
        self._layout_layers()

    def setFrameSize_(self, size):
        objc.super(AuroraBorderView, self).setFrameSize_(size)
        self._layout_layers()

    @objc.python_method
    def set_state(self, active, speed=4.2, intensity=1.0, idle_opacity=0.0, stops=None):
        self._active = bool(active)
        self._speed = float(speed)
        self._intensity = float(intensity)
        self._idle_opacity = float(idle_opacity)
        if stops is not None:
            self._stops = stops
        if self._built:
            self._apply_colors()
            self._sync_animation()

    @objc.python_method
    def _ensure_layers(self):
        if self._built:
            return
        root = self.layer()
        if root is None:
            return
        root.setMasksToBounds_(False)

        # Layer 1: wider soft halo ring
        halo_host = CALayer.layer()
        halo_host.setMasksToBounds_(False)
        halo_grad = CAGradientLayer.layer()
        halo_grad.setType_(kCAGradientLayerConic)
        halo_grad.setStartPoint_((0.5, 0.5))
        halo_grad.setEndPoint_((1.0, 0.5))
        halo_mask = CAShapeLayer.layer()
        halo_mask.setFillColor_(None)
        halo_mask.setStrokeColor_(NSColor.whiteColor().CGColor())
        halo_host.addSublayer_(halo_grad)
        halo_host.setMask_(halo_mask)
        root.addSublayer_(halo_host)

        # Layer 2: crisp inner specular rim
        rim_host = CALayer.layer()
        rim_host.setMasksToBounds_(False)
        rim_grad = CAGradientLayer.layer()
        rim_grad.setType_(kCAGradientLayerConic)
        rim_grad.setStartPoint_((0.5, 0.5))
        rim_grad.setEndPoint_((1.0, 0.5))
        rim_mask = CAShapeLayer.layer()
        rim_mask.setFillColor_(None)
        rim_mask.setStrokeColor_(NSColor.whiteColor().CGColor())
        rim_host.addSublayer_(rim_grad)
        rim_host.setMask_(rim_mask)
        root.addSublayer_(rim_host)

        self._halo_host = halo_host
        self._halo_grad = halo_grad
        self._halo_mask = halo_mask
        self._rim_host = rim_host
        self._rim_grad = rim_grad
        self._rim_mask = rim_mask
        self._built = True
        self._apply_colors()

    @objc.python_method
    def _apply_colors(self):
        if not self._built:
            return
        self._halo_grad.setColors_(_conic_colors(self._stops, alpha=0.45))
        self._rim_grad.setColors_(_conic_colors(self._stops, alpha=0.95))

    @objc.python_method
    def _layout_layers(self):
        if not self._built:
            return
        bounds = self.bounds()
        w, h = bounds.size.width, bounds.size.height
        if w <= 0 or h <= 0:
            return

        CATransaction.begin()
        CATransaction.setDisableActions_(True)

        # Oversized square so rotating 360 degrees always covers every corner.
        side = math.hypot(w, h) * 1.15
        grad_rect = CGRectMake((w - side) / 2.0, (h - side) / 2.0, side, side)

        for host, grad, mask, lw in (
            (self._halo_host, self._halo_grad, self._halo_mask, self._line_width * 2.8),
            (self._rim_host, self._rim_grad, self._rim_mask, self._line_width),
        ):
            host.setFrame_(bounds)
            # Setting bounds + position (not frame) keeps transform.rotation.z clean.
            grad.setBounds_(CGRectMake(0.0, 0.0, side, side))
            grad.setPosition_((w / 2.0, h / 2.0))
            mask.setFrame_(bounds)
            mask.setLineWidth_(lw)
            inset = self._line_width * 0.5
            r = max(1.0, min(self._corner_radius, (w - inset * 2.0) / 2.0, (h - inset * 2.0) / 2.0))
            path = CGPathCreateWithRoundedRect(
                CGRectMake(inset, inset, max(1.0, w - inset * 2.0), max(1.0, h - inset * 2.0)),
                r,
                r,
                None,
            )
            mask.setPath_(path)

        CATransaction.commit()

    @objc.python_method
    def _pause_animation(self):
        if not self._built:
            return
        self._halo_grad.removeAnimationForKey_("auroraSpin")
        self._rim_grad.removeAnimationForKey_("auroraSpin")

    @objc.python_method
    def _sync_animation(self):
        if not self._built:
            return
        if self._active and self.window() is not None:
            self._halo_host.setOpacity_(0.55 * self._intensity)
            self._rim_host.setOpacity_(0.95 * self._intensity)
            anim = _rotation_animation(self._speed)
            self._halo_grad.addAnimation_forKey_(anim, "auroraSpin")
            self._rim_grad.addAnimation_forKey_(anim, "auroraSpin")
        else:
            self._pause_animation()
            self._halo_host.setOpacity_(0.0)
            self._rim_host.setOpacity_(self._idle_opacity)


class AuroraBackgroundView(NSView):
    """Soft, slowly drifting Aurora wash for hero banners and featured cards.

    Automatically pauses its Core Animation drift whenever the view leaves a
    window so off-screen pages cost 0% GPU.
    """

    def initWithCornerRadius_opacity_(self, corner_radius=14.0, opacity=0.16):
        self = objc.super(AuroraBackgroundView, self).init()
        if self is None:
            return None
        self._corner_radius = float(corner_radius)
        self._opacity = float(opacity)
        self._grad = None
        self.setWantsLayer_(True)
        return self

    def viewDidMoveToWindow(self):
        objc.super(AuroraBackgroundView, self).viewDidMoveToWindow()
        if self.window() is not None:
            self._ensure_layer()
            self._layout_layer()
            self._start_drift()
        else:
            self._stop_drift()

    def layout(self):
        objc.super(AuroraBackgroundView, self).layout()
        self._layout_layer()

    def setFrameSize_(self, size):
        objc.super(AuroraBackgroundView, self).setFrameSize_(size)
        self._layout_layer()

    @objc.python_method
    def _ensure_layer(self):
        if self._grad is not None:
            return
        root = self.layer()
        if root is None:
            return
        root.setCornerRadius_(self._corner_radius)
        root.setMasksToBounds_(True)
        root.setBorderWidth_(1.0)
        root.setBorderColor_(_cg_color((0.55, 0.45, 0.96), alpha=0.22))

        grad = CAGradientLayer.layer()
        grad.setType_(kCAGradientLayerAxial)
        grad.setColors_([
            _cg_color((0.13, 0.83, 0.93), self._opacity * 0.85),
            _cg_color((0.39, 0.40, 0.95), self._opacity),
            _cg_color((0.66, 0.33, 0.97), self._opacity * 0.95),
            _cg_color((0.93, 0.28, 0.60), self._opacity * 0.70),
        ])
        grad.setStartPoint_((0.0, 1.0))
        grad.setEndPoint_((1.0, 0.0))
        root.insertSublayer_atIndex_(grad, 0)
        self._grad = grad

    @objc.python_method
    def _layout_layer(self):
        if self._grad is None:
            return
        CATransaction.begin()
        CATransaction.setDisableActions_(True)
        self._grad.setFrame_(self.bounds())
        CATransaction.commit()

    @objc.python_method
    def _start_drift(self):
        if self._grad is None:
            return
        timing = CAMediaTimingFunction.functionWithName_(
            kCAMediaTimingFunctionEaseInEaseOut
        )
        start_anim = CABasicAnimation.animationWithKeyPath_("startPoint")
        start_anim.setFromValue_((0.0, 1.0))
        start_anim.setToValue_((0.35, 0.0))
        start_anim.setDuration_(8.5)
        start_anim.setAutoreverses_(True)
        start_anim.setRepeatCount_(float("inf"))
        start_anim.setTimingFunction_(timing)
        start_anim.setRemovedOnCompletion_(False)

        end_anim = CABasicAnimation.animationWithKeyPath_("endPoint")
        end_anim.setFromValue_((1.0, 0.0))
        end_anim.setToValue_((0.65, 1.0))
        end_anim.setDuration_(8.5)
        end_anim.setAutoreverses_(True)
        end_anim.setRepeatCount_(float("inf"))
        end_anim.setTimingFunction_(timing)
        end_anim.setRemovedOnCompletion_(False)

        self._grad.addAnimation_forKey_(start_anim, "auroraStart")
        self._grad.addAnimation_forKey_(end_anim, "auroraEnd")

    @objc.python_method
    def _stop_drift(self):
        if self._grad is None:
            return
        self._grad.removeAnimationForKey_("auroraStart")
        self._grad.removeAnimationForKey_("auroraEnd")


class AuroraIconBadge(NSView):
    """Vibrant Aurora gradient squircle hosting a crisp white icon/logo."""

    def initWithImagePath_size_cornerRadius_(self, image_path, size=48.0, corner_radius=13.0):
        self = objc.super(AuroraIconBadge, self).init()
        if self is None:
            return None
        self._size = float(size)
        self._corner_radius = float(corner_radius)
        self._grad = None
        self.setWantsLayer_(True)

        icon = NSImage.alloc().initByReferencingFile_(image_path)
        image_view = NSImageView.alloc().init()
        image_view.setTranslatesAutoresizingMaskIntoConstraints_(False)
        image_view.setImage_(icon)
        image_view.setImageScaling_(NSImageScaleProportionallyUpOrDown)
        self.addSubview_(image_view)

        inset = size * 0.16
        from AppKit import NSLayoutConstraint

        NSLayoutConstraint.activateConstraints_([
            self.widthAnchor().constraintEqualToConstant_(size),
            self.heightAnchor().constraintEqualToConstant_(size),
            image_view.topAnchor().constraintEqualToAnchor_constant_(self.topAnchor(), inset),
            image_view.bottomAnchor().constraintEqualToAnchor_constant_(self.bottomAnchor(), -inset),
            image_view.leadingAnchor().constraintEqualToAnchor_constant_(self.leadingAnchor(), inset),
            image_view.trailingAnchor().constraintEqualToAnchor_constant_(self.trailingAnchor(), -inset),
        ])
        return self

    def viewDidMoveToWindow(self):
        objc.super(AuroraIconBadge, self).viewDidMoveToWindow()
        if self.window() is not None:
            self._ensure_layer()
            self._layout_layer()

    def layout(self):
        objc.super(AuroraIconBadge, self).layout()
        self._layout_layer()

    @objc.python_method
    def _ensure_layer(self):
        if self._grad is not None:
            return
        root = self.layer()
        if root is None:
            return
        root.setMasksToBounds_(False)
        root.setShadowColor_(_cg_color((0.45, 0.36, 0.96), 0.7))
        root.setShadowOpacity_(0.45)
        root.setShadowRadius_(10.0)
        root.setShadowOffset_((0.0, -2.0))

        grad = CAGradientLayer.layer()
        grad.setType_(kCAGradientLayerAxial)
        grad.setCornerRadius_(self._corner_radius)
        grad.setMasksToBounds_(True)
        grad.setColors_([
            _cg_color((0.16, 0.76, 0.96), 1.0),
            _cg_color((0.39, 0.40, 0.95), 1.0),
            _cg_color((0.68, 0.31, 0.96), 1.0),
            _cg_color((0.91, 0.29, 0.62), 1.0),
        ])
        grad.setStartPoint_((0.0, 1.0))
        grad.setEndPoint_((1.0, 0.0))
        grad.setBorderWidth_(1.0)
        grad.setBorderColor_(_cg_color((1.0, 1.0, 1.0), 0.25))
        root.insertSublayer_atIndex_(grad, 0)
        self._grad = grad

    @objc.python_method
    def _layout_layer(self):
        if self._grad is None:
            return
        CATransaction.begin()
        CATransaction.setDisableActions_(True)
        self._grad.setFrame_(self.bounds())
        CATransaction.commit()


class PulseDotView(NSView):
    """A crisp status dot with a smooth GPU-pulsing halo ring."""

    def initWithFrame_(self, frame):
        self = objc.super(PulseDotView, self).initWithFrame_(frame)
        if self is None:
            return None
        self._halo = None
        self._dot = None
        self._pulsing = False
        self._color = (0.93, 0.28, 0.60)
        self.setWantsLayer_(True)
        return self

    def viewDidMoveToWindow(self):
        objc.super(PulseDotView, self).viewDidMoveToWindow()
        if self.window() is not None:
            self._ensure_layers()
            self._sync()
        else:
            self._stop_anim()

    @objc.python_method
    def set_appearance(self, rgb, pulsing=True):
        self._color = rgb
        self._pulsing = bool(pulsing)
        if self._dot is not None:
            self._sync()

    @objc.python_method
    def _ensure_layers(self):
        if self._dot is not None:
            return
        root = self.layer()
        if root is None:
            return
        root.setMasksToBounds_(False)
        bounds = self.bounds()
        size = min(bounds.size.width, bounds.size.height)
        cx, cy = bounds.size.width / 2.0, bounds.size.height / 2.0

        halo = CALayer.layer()
        halo.setBounds_(CGRectMake(0.0, 0.0, size, size))
        halo.setPosition_((cx, cy))
        halo.setCornerRadius_(size / 2.0)
        root.addSublayer_(halo)

        dot = CALayer.layer()
        dot.setBounds_(CGRectMake(0.0, 0.0, size, size))
        dot.setPosition_((cx, cy))
        dot.setCornerRadius_(size / 2.0)
        root.addSublayer_(dot)

        self._halo = halo
        self._dot = dot

    @objc.python_method
    def _stop_anim(self):
        if self._halo is not None:
            self._halo.removeAnimationForKey_("pulseScale")
            self._halo.removeAnimationForKey_("pulseFade")

    @objc.python_method
    def _sync(self):
        if self._dot is None:
            return
        cg = _cg_color(self._color, 1.0)
        self._dot.setBackgroundColor_(cg)
        self._halo.setBackgroundColor_(cg)
        if self._pulsing and self.window() is not None:
            self._halo.setOpacity_(0.55)
            timing = CAMediaTimingFunction.functionWithName_(
                kCAMediaTimingFunctionEaseInEaseOut
            )
            scale = CABasicAnimation.animationWithKeyPath_("transform.scale")
            scale.setFromValue_(1.0)
            scale.setToValue_(2.2)
            scale.setDuration_(1.3)
            scale.setRepeatCount_(float("inf"))
            scale.setTimingFunction_(timing)
            scale.setRemovedOnCompletion_(False)

            fade = CABasicAnimation.animationWithKeyPath_("opacity")
            fade.setFromValue_(0.6)
            fade.setToValue_(0.0)
            fade.setDuration_(1.3)
            fade.setRepeatCount_(float("inf"))
            fade.setTimingFunction_(timing)
            fade.setRemovedOnCompletion_(False)

            self._halo.addAnimation_forKey_(scale, "pulseScale")
            self._halo.addAnimation_forKey_(fade, "pulseFade")
        else:
            self._stop_anim()
            self._halo.setOpacity_(0.0)
