"""The macOS puck: a native NSPanel, not a Tk window.

Architecture B from PORTING-MACOS.md section 3. Tk-Aqua cannot express what
this window needs, and every visible defect on macOS traced back to that:

  - the opaque box around the pill   -tranparentcolor is Windows-only, so the
                                     chroma key never took and the #010101
                                     background rendered as a rectangle
  - the pixelated mark               Tk draws one image pixel per point, so a
                                     28px bitmap is blown up 2x on Retina
  - focus flicker on every paste     no WS_EX_NOACTIVATE equivalent, so the
                                     puck could take focus and paste() had to
                                     claw it back

An NSPanel with NSWindowStyleMaskNonactivatingPanel fixes all three at once:
it can never become key, an NSVisualEffectView gives real blur behind real
rounded corners, and everything is drawn with Core Graphics at device
resolution.

The public surface is deliberately the same as vfwidget.Widget - post(),
run(), always, follow - so puck.py does not care which one it got.
"""
import math
import queue
import threading
import time

import objc

import vfmark
import vftheme
from AppKit import (
    NSApplication, NSPanel, NSView, NSVisualEffectView, NSColor, NSBezierPath,
    NSScreen, NSFont, NSAttributedString, NSMakeRect, NSMakePoint,
    NSForegroundColorAttributeName, NSFontAttributeName, NSMenu, NSMenuItem,
    NSEvent, NSTrackingArea, NSCursor, NSApp, NSStatusBar, NSImage,
)
from Foundation import NSObject, NSTimer, NSMutableParagraphStyle
import AppKit

# Style/behaviour constants pyobjc does not always re-export by name.
NONACTIVATING_PANEL = 1 << 7
BORDERLESS = 0
STATUS_LEVEL = 25                       # above normal windows, below alerts
JOIN_ALL_SPACES = 1 << 0
STATIONARY = 1 << 4
FULLSCREEN_AUX = 1 << 8
MATERIAL_HUD = 13                       # NSVisualEffectMaterialHUDWindow
BLEND_BEHIND = 0                        # NSVisualEffectBlendingModeBehindWindow
STATE_ACTIVE = 1                        # NSVisualEffectStateActive

H = 44.0
PAD = 13.0
CORNER = H / 2.0

# The logo mark, same 256-unit drawing as vfmark - but stroked with Core
# Graphics instead of rasterised by Pillow, so it is sharp at any scale and
# its slots can animate per frame without re-rendering a bitmap.
MARK = 26.0
SLOT_ROWS = vfmark.ROWS[3]
SLOT_H = vfmark.SLOT_H[3]
SLOT_MIN, SLOT_MAX = vfmark.SLOT_MIN, vfmark.SLOT_MAX

WIDTHS = {"idle": 58.0, "recording": 210.0, "transcribing": 190.0,
          "done": 300.0, "error": 190.0, "error_wide": 300.0}
# The longest message the narrow error panel fits, as on Windows.
ERROR_CHARS = 16

# Derived from vftheme, never redeclared. Hand-typed approximations had already
# drifted from the tokens on every one of these - LIVE was #fa5c5c against the
# real #ff4d5e - which is the exact failure vftheme was created to end.
INK = vftheme.rgbf(vftheme.TEXT)
MUTED = vftheme.rgbf(vftheme.MUTED)
LIVE = vftheme.rgbf(vftheme.LIVE)
BUSY = vftheme.rgbf(vftheme.BUSY)
GOOD = vftheme.rgbf(vftheme.GOOD)
WARN = vftheme.rgbf(vftheme.WARN)


def _c(rgb, a=1.0):
    return NSColor.colorWithCalibratedRed_green_blue_alpha_(
        rgb[0], rgb[1], rgb[2], a)


class PuckView(NSView):
    """Everything inside the panel, drawn with Core Graphics."""

    def initWithPuck_(self, puck):
        self = objc.super(PuckView, self).initWithFrame_(
            NSMakeRect(0, 0, WIDTHS["idle"], H))
        if self is None:
            return None
        self._puck = puck
        return self

    def isFlipped(self):
        return False

    # -- drawing ---------------------------------------------------------
    def drawRect_(self, rect):
        p = self._puck
        w = self.frame().size.width
        self._draw_edge(w)
        self._draw_bars(p)
        text = p.text or ""
        if text:
            self._draw_text(text, PAD + self._bars_width() + 10, w)

    @objc.python_method
    def _draw_edge(self, w):
        """The hairline native HUD surfaces carry, drawn inside the mask."""
        inset = 0.5
        r = NSMakeRect(inset, inset, w - 2 * inset, H - 2 * inset)
        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            r, CORNER - inset, CORNER - inset)
        path.setLineWidth_(1.0)
        _c((1.0, 1.0, 1.0), 0.14).set()
        path.stroke()

    @objc.python_method
    def _bars_width(self):
        return MARK

    # The mark lives in vfmark's 256-unit box. AppKit's origin is bottom-left
    # and that box is top-left, so every y is flipped on the way in.
    @objc.python_method
    def _mx(self, v):
        return PAD + v * MARK / vfmark.BOX

    @objc.python_method
    def _my(self, v):
        return (H - MARK) / 2.0 + (vfmark.BOX - v) * MARK / vfmark.BOX

    @objc.python_method
    def _draw_bars(self, p):
        """The logo mark: mic body, arc, stand - slots carrying the level."""
        colour = {"idle": MUTED, "recording": LIVE, "transcribing": BUSY,
                  "done": GOOD, "error": WARN}.get(p.state, MUTED)
        if getattr(p, "cancelling", False):
            colour = WARN
        _c(colour, 0.97).set()
        stroke = vfmark.stroke_for(int(MARK)) * MARK / vfmark.BOX

        # body
        x1, y1, x2, y2 = vfmark.CAPSULE
        body = NSMakeRect(self._mx(x1), self._my(y2),
                          self._mx(x2) - self._mx(x1),
                          self._my(y1) - self._my(y2))
        r = vfmark.CAPSULE_R * MARK / vfmark.BOX
        path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(body, r, r)
        path.setLineWidth_(stroke)
        path.stroke()

        # slots - the level, exactly as the Windows mark shows it
        for i, row in enumerate(SLOT_ROWS):
            length = p.slot_length(i)
            if length < SLOT_MIN:
                continue
            half = length / 2.0
            sx1, sx2 = vfmark.CENTRE_X - half, vfmark.CENTRE_X + half
            rect = NSMakeRect(self._mx(sx1), self._my(row + SLOT_H),
                              self._mx(sx2) - self._mx(sx1),
                              self._my(row) - self._my(row + SLOT_H))
            rr = rect.size.height / 2.0
            NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                rect, rr, rr).fill()

        # the arc under the mic
        ax1, ay1, ax2, ay2 = vfmark.ARC
        cx = (self._mx(ax1) + self._mx(ax2)) / 2.0
        cy = (self._my(ay1) + self._my(ay2)) / 2.0
        radius = (self._mx(ax2) - self._mx(ax1)) / 2.0
        arc = NSBezierPath.bezierPath()
        arc.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_(
            NSMakePoint(cx, cy), radius, 180.0, 360.0)
        arc.setLineWidth_(vfmark.ARC_STROKE * MARK / vfmark.BOX)
        arc.stroke()

        # stem and base
        for box in (vfmark.STEM, vfmark.BASE):
            bx1, by1, bx2, by2 = box
            rect = NSMakeRect(self._mx(bx1), self._my(by2),
                              self._mx(bx2) - self._mx(bx1),
                              self._my(by1) - self._my(by2))
            rr = min(rect.size.width, rect.size.height) / 2.0
            NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                rect, rr, rr).fill()

    @objc.python_method
    def _draw_text(self, text, x, w):
        avail = w - x - PAD
        if avail < 20:
            return
        font = NSFont.systemFontOfSize_(12.0)
        style = NSMutableParagraphStyle.alloc().init()
        style.setLineBreakMode_(4)                       # truncate tail
        attrs = {NSFontAttributeName: font,
                 NSForegroundColorAttributeName: _c(INK, 0.96),
                 AppKit.NSParagraphStyleAttributeName: style}
        s = NSAttributedString.alloc().initWithString_attributes_(text, attrs)
        s.drawInRect_(NSMakeRect(x, (H - 16) / 2.0, avail, 16))

    # -- interaction -----------------------------------------------------
    def mouseDown_(self, event):
        self._puck.drag_start(NSEvent.mouseLocation())

    def mouseDragged_(self, event):
        self._puck.drag_move(NSEvent.mouseLocation())

    def mouseUp_(self, event):
        self._puck.drag_end()

    def rightMouseDown_(self, event):
        self._puck.show_menu(event, self)


class _Timer(NSObject):
    """Objective-C target for the animation timer."""

    def initWithPuck_(self, puck):
        self = objc.super(_Timer, self).init()
        if self is None:
            return None
        self._puck = puck
        return self

    def tick_(self, timer):
        self._puck.tick()


class MacPuck:
    """The macOS puck. Same surface as vfwidget.Widget."""

    def __init__(self, cfg, on_menu=None):
        self.cfg = cfg
        self.on_menu = on_menu or {}
        self.q = queue.Queue()
        self.state = "idle"
        self.text = ""
        self.target_name = ""
        self.level = 0.0
        self.peak = 0.0
        self.phase = 0.0
        self.visible = False
        self.always = bool(cfg.get("widget_always", False))
        self.follow = bool(cfg.get("widget_follow", True))
        self.anchor = cfg.get("widget_anchor", "top_right")
        self._hide_at = 0.0
        self._drag_from = None
        self._drag_origin = None
        self._dragged = 0.0
        self.cancelling = False
        self._bars = list(vfmark.PHASE_SLOTS["idle"][:len(SLOT_ROWS)])

        self.app = NSApplication.sharedApplication()
        # Accessory: no Dock tile, no menu bar. The puck is the whole UI.
        self.app.setActivationPolicy_(1)

        rect = NSMakeRect(0, 0, WIDTHS["idle"], H)
        self.panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, BORDERLESS | NONACTIVATING_PANEL, 2, False)
        self.panel.setOpaque_(False)
        self.panel.setBackgroundColor_(NSColor.clearColor())
        self.panel.setLevel_(STATUS_LEVEL)
        self.panel.setHasShadow_(True)
        self.panel.setFloatingPanel_(True)
        self.panel.setBecomesKeyOnlyIfNeeded_(True)
        self.panel.setHidesOnDeactivate_(False)
        self.panel.setCollectionBehavior_(
            JOIN_ALL_SPACES | STATIONARY | FULLSCREEN_AUX)
        self.panel.setIgnoresMouseEvents_(False)
        self.panel.setMovableByWindowBackground_(False)

        blur = NSVisualEffectView.alloc().initWithFrame_(rect)
        blur.setMaterial_(MATERIAL_HUD)
        blur.setBlendingMode_(BLEND_BEHIND)
        blur.setState_(STATE_ACTIVE)
        blur.setWantsLayer_(True)
        blur.layer().setCornerRadius_(CORNER)
        blur.layer().setMasksToBounds_(True)
        # Pin the appearance. Left to follow the system, the HUD material goes
        # milky white in Light Mode and the design tokens - built for a dark
        # surface - stop reading at all.
        try:
            blur.setAppearance_(AppKit.NSAppearance.appearanceNamed_(
                "NSAppearanceNameVibrantDark"))
        except Exception:
            pass
        self.panel.setContentView_(blur)

        self.view = PuckView.alloc().initWithPuck_(self)
        self.view.setFrame_(rect)
        blur.addSubview_(self.view)

        self._build_status_item()
        self._place(WIDTHS["idle"])
        if self.always:
            self._show()

        self._timer_target = _Timer.alloc().initWithPuck_(self)
        self.timer = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(
            1.0 / 30.0, self._timer_target, "tick:", None, True)
        AppKit.NSRunLoop.currentRunLoop().addTimer_forMode_(
            self.timer, AppKit.NSRunLoopCommonModes)

    # -- menu bar ---------------------------------------------------------
    # Symbol per state, so the menu bar says what the app is doing without the
    # puck having to be on screen. This is the one thing architecture A had to
    # give up (PORTING-MACOS.md section 2, risk 2); a native NSStatusItem can
    # share the puck's NSApplication, so it comes back for free.
    STATUS_SYMBOL = {
        "idle": ("mic", None),
        "recording": ("mic.fill", "systemRedColor"),
        "transcribing": ("waveform", "systemBlueColor"),
        "done": ("checkmark.circle.fill", "systemGreenColor"),
        "error": ("exclamationmark.triangle.fill", "systemOrangeColor"),
    }

    def _build_status_item(self):
        self.status_item = None
        try:
            bar = NSStatusBar.systemStatusBar()
            self.status_item = bar.statusItemWithLength_(-1.0)   # variable
            self._status_targets = []
            self.status_item.setMenu_(self._build_status_menu())
            self._set_status("idle")
        except Exception:
            self.status_item = None

    def _symbol(self, name, colour_sel):
        img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            name, "Puck")
        if img is None:
            return None
        if colour_sel:
            try:
                colour = getattr(NSColor, colour_sel)()
                conf = AppKit.NSImageSymbolConfiguration \
                    .configurationWithPaletteColors_([colour])
                img = img.imageWithSymbolConfiguration_(conf)
                img.setTemplate_(False)
            except Exception:
                img.setTemplate_(True)
        else:
            # Template: the menu bar tints it for light/dark itself.
            img.setTemplate_(True)
        return img

    def _set_status(self, state):
        if not self.status_item:
            return
        name, colour = self.STATUS_SYMBOL.get(state, self.STATUS_SYMBOL["idle"])
        img = self._symbol(name, colour)
        button = self.status_item.button()
        if button is None:
            return
        if img is not None:
            button.setImage_(img)
            button.setTitle_("")
        else:
            # No SF Symbols (very old macOS): fall back to a text glyph.
            button.setTitle_({"recording": "●", "transcribing": "◐",
                              "done": "✓", "error": "!"}.get(state, "○"))
        button.setToolTip_(f"Puck — {state}")

    def _build_status_menu(self):
        menu = NSMenu.alloc().init()
        header = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Puck", None, "")
        header.setEnabled_(False)
        menu.addItem_(header)
        menu.addItem_(NSMenuItem.separatorItem())
        for title, key in (("Settings…", "settings"),
                           ("Recalibrate voice", "calibrate"),
                           ("Microphone test", "mictest")):
            self._add_menu_item(menu, title, key)
        menu.addItem_(NSMenuItem.separatorItem())
        self._add_menu_item(menu, "Show log folder", "open_folder")
        self._add_menu_item(menu, "Reset puck position", "reset_pos")
        menu.addItem_(NSMenuItem.separatorItem())
        self._add_menu_item(menu, "Restart", "restart")
        self._add_menu_item(menu, "Quit Puck", "quit")
        return menu

    def _add_menu_item(self, menu, title, key):
        fn = self.on_menu.get(key)
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            title, None, "")
        if fn:
            target = _MenuTarget.alloc().initWithCallable_(fn)
            self._status_targets.append(target)     # menus do not retain these
            item.setTarget_(target)
            item.setAction_("fire:")
        else:
            item.setEnabled_(False)
        menu.addItem_(item)
        return item

    # -- geometry ---------------------------------------------------------
    def _screen_frame(self):
        s = NSScreen.mainScreen()
        return s.visibleFrame() if s else NSMakeRect(0, 0, 1440, 900)

    def _place(self, width):
        f = self._screen_frame()
        pos = self.cfg.get("widget_pos")
        if pos and len(pos) == 2:
            x, y = float(pos[0]), float(pos[1])
        else:
            x = f.origin.x + (f.size.width - width) / 2.0
            y = f.origin.y + 28.0                  # bottom centre, like a HUD
        self.panel.setFrame_display_(NSMakeRect(x, y, width, H), True)
        self.view.setFrame_(NSMakeRect(0, 0, width, H))
        cv = self.panel.contentView()
        cv.setFrame_(NSMakeRect(0, 0, width, H))

    def _resize(self, width):
        fr = self.panel.frame()
        if abs(fr.size.width - width) < 0.5:
            return
        self.panel.setFrame_display_animate_(
            NSMakeRect(fr.origin.x, fr.origin.y, width, H), True, False)
        self.view.setFrame_(NSMakeRect(0, 0, width, H))
        self.panel.contentView().setFrame_(NSMakeRect(0, 0, width, H))

    def _show(self):
        if not self.visible:
            self.panel.orderFrontRegardless()
            self.visible = True

    def _hide(self):
        if self.visible and not self.always:
            self.panel.orderOut_(None)
            self.visible = False

    # -- animation --------------------------------------------------------
    def slot_length(self, i):
        return self._bars[i]

    def _target_bars(self):
        """Slot lengths in 256-box units, one per row of the mark."""
        n = len(SLOT_ROWS)
        if self.state == "recording":
            lvl = min(1.0, self.level * 12.0)
            out = []
            for i in range(n):
                # the middle row reacts hardest, so it reads as a voice
                weight = 1.0 - abs(i - (n - 1) / 2.0) / (n + 1)
                wobble = 0.74 + 0.26 * math.sin(self.phase * 3.6 + i * 1.3)
                out.append(SLOT_MIN + (SLOT_MAX - SLOT_MIN) * lvl * weight * wobble)
            return out
        if self.state == "transcribing":
            return [SLOT_MIN + (SLOT_MAX - SLOT_MIN) * 0.5 *
                    (0.5 + 0.5 * math.sin(self.phase * 4.0 + i * 1.1))
                    for i in range(n)]
        if self.state == "done":
            return [SLOT_MAX] * n
        return list(vfmark.PHASE_SLOTS["idle"][:n])

    def tick(self):
        self._drain()
        self.phase += 1.0 / 30.0
        target = self._target_bars()
        for i, t in enumerate(target):
            self._bars[i] += (t - self._bars[i]) * 0.35
        if self._hide_at and time.time() > self._hide_at:
            self._hide_at = 0.0
            self.state = "idle"
            self.text = ""
            self._set_status("idle")
            self._resize(WIDTHS["idle"])
            self._hide()
        if self.visible:
            self.view.setNeedsDisplay_(True)

    # -- the queue --------------------------------------------------------
    def post(self, state, **kw):
        self.q.put((state, kw))

    def _drain(self):
        while True:
            try:
                state, kw = self.q.get_nowait()
            except queue.Empty:
                return
            self._apply(state, kw)

    def _apply(self, state, kw):
        if state == "level":
            self.level = float(kw.get("value", 0.0))
            self.peak = max(self.peak * 0.92, self.level)
            return
        if state == "target":
            self.target_name = kw.get("name", "")
            return
        if state == "partial":
            self.text = kw.get("text", "")
            self._resize(WIDTHS["done"])
            return
        if state == "quit":
            self.stop()
            return

        self.state = state
        self.text = kw.get("text", "") or ""
        self._set_status("transcribing" if state == "instructing" else state)
        if state == "recording":
            self.text = self.target_name and f"Listening — {self.target_name}" \
                or "Listening"
            self._resize(WIDTHS["recording"])
            self._hide_at = 0.0
            self._show()
        elif state in ("transcribing", "instructing"):
            self.state = "transcribing"
            self.text = "Transcribing…"
            self._resize(WIDTHS["transcribing"])
            self._hide_at = 0.0
            self._show()
        elif state == "done":
            self._resize(WIDTHS["done"])
            self._show()
            self._hide_at = time.time() + 2.6
        elif state == "error":
            # Wide when the message names a device, as on Windows. A device
            # name also takes longer to read than "No speech" does.
            wide = len(self.text) > ERROR_CHARS
            self._resize(WIDTHS["error_wide"] if wide else WIDTHS["error"])
            self._show()
            self._hide_at = time.time() + (2.9 if wide else 1.8)

    # -- interaction ------------------------------------------------------
    # A click is not a cancel. Discarding takes a deliberate drag away from
    # where the puck sits - the gesture the README describes - because the
    # puck lives at the bottom of the screen where stray clicks land, and
    # losing a dictation to one is the worst thing this window can do.
    DISCARD_TRAVEL = 70.0

    def drag_start(self, where):
        self._drag_from = (where.x, where.y)
        self._drag_origin = self.panel.frame().origin
        self._dragged = 0.0
        self.cancelling = False

    def drag_move(self, where):
        if self._drag_from is None:
            return
        dx = where.x - self._drag_from[0]
        dy = where.y - self._drag_from[1]
        self._dragged = math.hypot(dx, dy)
        fr = self.panel.frame()
        self.panel.setFrameOrigin_(NSMakePoint(self._drag_origin.x + dx,
                                               self._drag_origin.y + dy))
        if self.state == "recording":
            arm = self._dragged >= self.DISCARD_TRAVEL
            if arm != self.cancelling:
                self.cancelling = arm
                self.text = "Release to discard" if arm else (
                    self.target_name and f"Listening — {self.target_name}"
                    or "Listening")
                self.view.setNeedsDisplay_(True)

    def drag_end(self):
        travelled, self._drag_from = self._dragged, None
        if self.cancelling and self.state == "recording":
            self.cancelling = False
            fn = self.on_menu.get("cancel")
            if fn:
                fn()
            return
        if travelled < 4.0:
            # A real click, not a drag.
            if self.state == "done":
                fn = self.on_menu.get("undo")
                if fn:
                    fn()
            return
        # Dragged but not far enough to discard: it was a move, so remember it.
        fn = self.on_menu.get("moved")
        if fn:
            o = self.panel.frame().origin
            fn(int(o.x), int(o.y))

    def show_menu(self, event, view):
        menu = NSMenu.alloc().init()
        def add(title, key):
            fn = self.on_menu.get(key)
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                title, None, "")
            if fn:
                handler = _MenuTarget.alloc().initWithCallable_(fn)
                self._menu_targets.append(handler)
                item.setTarget_(handler)
                item.setAction_("fire:")
            menu.addItem_(item)
        self._menu_targets = []
        add("Settings…", "settings")
        add("Recalibrate voice", "calibrate")
        add("Microphone test", "mictest")
        menu.addItem_(NSMenuItem.separatorItem())
        add("Reset position", "reset_pos")
        menu.addItem_(NSMenuItem.separatorItem())
        add("Restart", "restart")
        add("Quit", "quit")
        NSMenu.popUpContextMenu_withEvent_forView_(menu, event, view)

    def toggle_always(self):
        self.always = not self.always
        fn = self.on_menu.get("always")
        if fn:
            fn(self.always)
        if self.always:
            self._show()

    def toggle_follow(self):
        self.follow = not self.follow
        fn = self.on_menu.get("follow")
        if fn:
            fn(self.follow)

    def reset_position(self):
        self.cfg["widget_pos"] = None
        self._place(self.panel.frame().size.width)

    # -- lifecycle --------------------------------------------------------
    def run(self):
        self.app.run()

    def stop(self):
        try:
            self.app.terminate_(None)
        except Exception:
            pass


class _MenuTarget(NSObject):
    def initWithCallable_(self, fn):
        self = objc.super(_MenuTarget, self).init()
        if self is None:
            return None
        self._fn = fn
        return self

    def fire_(self, sender):
        try:
            self._fn()
        except Exception:
            pass
