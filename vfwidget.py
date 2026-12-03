"""Floating status puck for Puck.

A borderless always-on-top overlay showing recording state and input level.
Created with WS_EX_NOACTIVATE so it can never take keyboard focus - otherwise
the Ctrl+V paste would land here instead of the window the user is typing into.

The puck collapses: height is constant, width is only as wide as the current
state needs. The level meter is a ring sweep driven by the peak-held RMS.

Left-drag moves it (and pins it). Right-click opens a menu.

The one exception to the constant height is the card: while recording, the
live transcript wraps below the capsule's header row, so a long dictation can
be read back as it is spoken.
"""
import math
import time
import queue
import tkinter as tk

from PIL import ImageTk

import vfmark
import vfplatform

from vftheme import (TRANSPARENT, BG, EDGE, TEXT, MUTED, DIM,
                     LIVE, BUSY, GOOD, WARN, CMD, FONT, FONT_MONO, SIZE_PILL,
                     rgb)

H = 44                      # constant height in every state
RADIUS = 22                 # full-height capsule
WIDTHS = {
    "idle": 46,
    "recording": 176,
    "recording_target": 276,   # wider, to name the window the text will land in
    "cancel": 198,
    "partial": 328,
    "instructing": 184,
    "transcribing": 160,
    "done": 276,
    "error": 164,
    "error_wide": 276,         # when the message has a device to name
}
MAX_W = max(WIDTHS.values())

# The card: the live transcript while recording, wrapped. Wider than any
# capsule, and the only shape that is taller than H.
# Deliberately not in WIDTHS: follow_foreground() reserves MAX_W of room for
# every state, and letting the card set that would shove the idle puck left
# in every window for the sake of a shape it shows a few times an hour.
CARD_W = 440
CARD_RADIUS = 18
CARD_PAD = 12
CARD_TEXT_W = CARD_W - 45 - CARD_PAD      # 45 is LABEL_X, defined below
CARD_LINES = 6              # the live transcript shows at most this many
LINE_H = 17                 # one wrapped line of the pill font, roughly

# The glyph is the logo mark itself, not an icon of one: the puck, the tray
# icon and the app icon are one instrument drawn at three sizes. Geometry is
# the mark's 256-unit box (see vftray.mark) scaled down to 28px.
MARK_SIZE = 28
MARK_X, MARK_Y = 9, 8
MARK_BOX = 256.0
MARK_CAPSULE = (90, 22, 166, 150)
MARK_CAPSULE_R = 38
MARK_STROKE = 20            # the 32-rung weight, per the spec
MARK_ARC = (54, 52, 202, 200)
MARK_ARC_STROKE = 18
MARK_STEM = (116, 196, 140, 216)
MARK_BASE = (86, 212, 170, 232)
SLOT_ROWS = (52, 86, 120)
SLOT_H = 14
SLOT_MIN, SLOT_MAX = 16, 52
SLOT_CENTRE = 128
LABEL_X = 45
TIMER_INSET = 14
LABEL_CHARS = 30
# What the 164px error capsule fits: 105px of room from LABEL_X to the timer
# inset, and "Nothing captured" measures 103. Anything longer takes the wide
# variant rather than running off the right edge.
ERROR_CHARS = 16

BOTTOM_MARGIN = 110
FOLLOW_MARGIN = 16
TITLEBAR_OFFSET = 44
ANCHORS = ("top_right", "top_center", "bottom_right", "bottom_center")
ANCHOR_LABELS = {
    "top_right": "Top right", "top_center": "Top centre",
    "bottom_right": "Bottom right", "bottom_center": "Bottom centre",
}

# Level mapping for the ring sweep.
LEVEL_FULL = 0.12           # rms of a loud but clean voice
CLIP_LEVEL = 0.35
CANCEL_TRAVEL = 64        # drag this far while recording to discard it
DRAG_SLOP = 5             # a press that moves less than this is a click
TRAVEL_MS = 160           # transcribing: slots cycle this far apart

# Still slot lengths per state, in 256-box units.
PHASE_SLOTS = {
    "idle": (24, 20, 18),
    "done": (SLOT_MAX, SLOT_MAX, SLOT_MAX),
    "error": (0, 14, 0),
}

FADE_STEPS = 6

def _foreground_rect():
    """Screen rect of the focused window, or None.

    On Windows this is safe because the puck is WS_EX_NOACTIVATE and so can
    never report itself as the foreground window. Tk-Aqua offers no such
    guarantee, so vfplatform makes the self check explicit - without it the
    puck would follow itself around the screen.
    """
    return vfplatform.foreground_rect()


def _virtual_screen():
    return vfplatform.virtual_screen()


def _rounded_points(x1, y1, x2, y2, r, seg=6):
    """Outline of a rounded rectangle, as real arc points."""
    r = min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0)
    corners = (
        (x2 - r, y1 + r, -90, 0),
        (x2 - r, y2 - r, 0, 90),
        (x1 + r, y2 - r, 90, 180),
        (x1 + r, y1 + r, 180, 270),
    )
    pts = []
    for cx, cy, a0, a1 in corners:
        for i in range(seg + 1):
            a = math.radians(a0 + (a1 - a0) * i / seg)
            pts.extend((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def _capsule_points(w, h, r, seg=8):
    """Outline of a capsule, as real arc points.

    The usual 12-point smoothed rounded-rect degenerates when the radius
    reaches half the box - the idle puck is 44x44 with r=22 and came out a
    squircle. Sampling the corner arcs gives a true circle at that size and a
    correct capsule at every other width.
    """
    r = min(r, (w - 2) / 2.0, (h - 2) / 2.0)
    x1, y1, x2, y2 = 1, 1, w - 1, h - 1
    corners = (
        (x2 - r, y1 + r, -90, 0),      # top-right
        (x2 - r, y2 - r, 0, 90),       # bottom-right
        (x1 + r, y2 - r, 90, 180),     # bottom-left
        (x1 + r, y1 + r, 180, 270),    # top-left
    )
    pts = []
    for cx, cy, a0, a1 in corners:
        for i in range(seg + 1):
            a = math.radians(a0 + (a1 - a0) * i / seg)
            pts.extend((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


class Widget:
    """Runs on the main thread. Other threads talk to it through .post()."""

    def __init__(self, cfg=None, on_menu=None):
        self.cfg = cfg or {}
        self.on_menu = on_menu or {}
        self.always = bool(self.cfg.get("widget_always"))
        self.follow = bool(self.cfg.get("widget_follow", True))
        self.anchor = self.cfg.get("widget_anchor", "top_right")
        if self.anchor not in ANCHORS:
            self.anchor = "top_right"
        self.q = queue.Queue()

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=TRANSPARENT)
        try:
            self.root.wm_attributes("-transparentcolor", TRANSPARENT)
        except tk.TclError:
            pass

        self.width = WIDTHS["idle"]
        self.height = H
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        pos = self.cfg.get("widget_pos")
        if pos and len(pos) == 2:
            x, y = int(pos[0]), int(pos[1])
        else:
            x, y = (sw - MAX_W) // 2, sh - BOTTOM_MARGIN
        self.pos = (x, y)
        self.root.geometry(f"{self.width}x{H}+{x}+{y}")

        self.canvas = tk.Canvas(self.root, width=self.width, height=H,
                                bg=TRANSPARENT, highlightthickness=0)
        self.canvas.pack()

        self.shell = self.canvas.create_polygon(
            _capsule_points(self.width, H, RADIUS), smooth=False,
            fill=BG, outline=EDGE)
        self._build_mark()
        self.label = self.canvas.create_text(LABEL_X, H // 2, text="", anchor="w",
                                             fill=TEXT, font=(FONT, SIZE_PILL))
        self.timer = self.canvas.create_text(self.width - TIMER_INSET, H // 2,
                                             text="", anchor="e", fill=MUTED,
                                             font=(FONT_MONO, 8), state="hidden")

        self.level = 0.0
        self.peak = 0.0
        self.phase = 0
        self.state = "idle"
        self.started_at = 0.0
        self.alpha = 0.0
        self.target_alpha = 0.0
        self._drag = None
        self._dragged = False
        self._drag_origin = None
        self.cancelling = False
        self.target_name = ""
        self.transcript = ""        # what the card shows, to redraw it
        self._fade_job = None       # the after() that clears done/error

        self.canvas.bind("<Button-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._drag_end)
        self.canvas.bind("<Button-3>", self._show_menu)

        self._anchor_var = tk.StringVar(value=self.anchor)
        self.menu = tk.Menu(self.root, tearoff=0)
        self._build_menu()

        self._noactivate()
        if self.always:
            self._render_idle()
            self.alpha = self.target_alpha = 1.0
            self.root.attributes("-alpha", 1.0)
            self.root.deiconify()
        self.root.after(33, self._tick)

    # -- the mark ----------------------------------------------------------
    def _m(self, v):
        """Scale a coordinate from the mark's 256-unit box into the puck."""
        return v * MARK_SIZE / MARK_BOX

    def _build_mark(self):
        """Place the mark as a rendered image.

        Tk's canvas does not anti-alias, so drawing this with canvas primitives
        at 28px looked like a diagram rather than an icon. It is rendered in
        Pillow at 256 and downsampled instead - about 0.9ms a frame, and only
        re-rendered when the ink or the slot lengths actually change.
        """
        self._mark_key = None
        self._mark_photo = ImageTk.PhotoImage(
            vfmark.render(rgb(DIM), MARK_SIZE, slots=PHASE_SLOTS["idle"],
                          background=rgb(BG), rungs=3))
        self.mark = self.canvas.create_image(MARK_X, MARK_Y, anchor="nw",
                                             image=self._mark_photo)
        self._mark_ink = DIM
        self._mark_slots = PHASE_SLOTS["idle"]

    def _ink_mark(self, colour):
        self._mark_ink = colour
        self._refresh_mark()

    def _set_slots(self, lengths):
        self._mark_slots = tuple(round(float(v), 1) for v in lengths)
        self._refresh_mark()

    def _refresh_mark(self):
        key = (self._mark_ink, self._mark_slots)
        if key == self._mark_key:
            return
        self._mark_key = key
        img = vfmark.render(rgb(self._mark_ink), MARK_SIZE,
                            slots=self._mark_slots, background=rgb(BG), rungs=3)
        self._mark_photo.paste(img)

    # -- window plumbing ---------------------------------------------------
    def _noactivate(self):
        vfplatform.noactivate(self.root)

    def _place(self, width, height):
        """Where a window of this size goes, given where the puck is.

        self.pos is the capsule's top-left. A card grows down from there -
        except under a bottom anchor, where the bottom edge is the one that
        clears the window's input field, so it grows up instead - and is kept
        on screen either way.
        """
        x, y = self.pos
        if self.anchor.startswith("bottom"):
            y -= height - H
        vx, vy, vcx, vcy = _virtual_screen()
        x = max(vx, min(x, vx + vcx - width))
        y = max(vy, min(y, vy + vcy - height))
        return x, y

    def _reshape(self, width, height=H):
        """Grow or shrink, keeping the left edge fixed.

        Re-centring on resize would make a puck the user placed appear to crawl
        across the screen every time the state changed.
        """
        if width == self.width and height == self.height:
            return
        self.width, self.height = width, height
        # Use the position we last set, not winfo_x/y. Tk reports the geometry
        # it has processed, which lags a geometry() call made moments earlier -
        # so resizing right after a move would snap the puck back to where it
        # used to be.
        x, y = self._place(width, height)
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self.canvas.config(width=width, height=height)
        if height == H:
            pts = _capsule_points(width, H, RADIUS)
        else:
            pts = _rounded_points(1, 1, width - 1, height - 1, CARD_RADIUS)
        self.canvas.coords(self.shell, *pts)
        self.canvas.coords(self.timer, width - TIMER_INSET, H // 2)

    def _resize(self, width):
        """A capsule of this width: every state but the card."""
        self._reshape(width, H)

    def _apply_geometry(self):
        x, y = self._place(self.width, self.height)
        self.root.geometry(f"{self.width}x{self.height}+{x}+{y}")

    # -- the card ----------------------------------------------------------
    def _clear_card(self):
        self.canvas.delete("card")

    def _render_transcript(self, text):
        """The live transcript, wrapped below the header row.

        The card opens at the press, before anything has been heard, with a
        muted ellipsis where the words will land: a card that appeared only
        once the first words settled read as the puck doing nothing for the
        first second or two.

        Shows the tail when there is more than CARD_LINES of it - that is
        where the words just said are - by dropping words from the front
        until it fits. Each try is a bbox() on one text item; at one preview
        every PARTIAL_EVERY that costs nothing.
        """
        self._clear_card()
        self.transcript = text
        shown, ink = (text, TEXT) if text.strip() else ("…", MUTED)
        item = self.canvas.create_text(LABEL_X, H - 6, text=shown, anchor="nw",
                                       width=CARD_TEXT_W, fill=ink,
                                       font=(FONT, SIZE_PILL), tags=("card",))
        words = text.split()
        while len(words) > 8:
            x1, y1, x2, y2 = self.canvas.bbox(item)
            if y2 - y1 <= CARD_LINES * LINE_H:
                break
            words = words[max(1, len(words) // 6):]
            self.canvas.itemconfig(item, text="… " + " ".join(words))
        x1, y1, x2, y2 = self.canvas.bbox(item)
        self._reshape(CARD_W, max(H, y2 + CARD_PAD))

    # -- menu --------------------------------------------------------------
    def _build_menu(self):
        m = self.menu
        m.delete(0, "end")
        m.add_command(label="Settings…", command=lambda: self._call("settings"))
        m.add_command(label="Recalibrate voice…", command=lambda: self._call("calibrate"))
        m.add_command(label="Microphone test…", command=lambda: self._call("mictest"))
        m.add_separator()
        m.add_command(label="Hide when idle" if self.always else "Always show",
                      command=self.toggle_always)
        m.add_command(label=("Stop following active window" if self.follow
                             else "Follow active window"),
                      command=self.toggle_follow)
        pos_menu = tk.Menu(m, tearoff=0)
        for key in ANCHORS:
            pos_menu.add_radiobutton(label=ANCHOR_LABELS[key], value=key,
                                     variable=self._anchor_var,
                                     command=lambda k=key: self.set_anchor(k))
        m.add_cascade(label="Position", menu=pos_menu)
        m.add_command(label="Reset position", command=self.reset_position)
        recent = self.on_menu.get("recent")
        items = recent() if recent else []
        if items:
            m.add_separator()
            sub = tk.Menu(m, tearoff=0)
            for text in items:
                label = text if len(text) <= 44 else text[:43] + "…"
                sub.add_command(
                    label=label,
                    command=lambda t=text: self._call_arg("paste_recent", t))
            m.add_cascade(label="Paste recent", menu=sub)
        m.add_separator()
        m.add_command(label="Restart Puck", command=lambda: self._call("restart"))
        m.add_command(label="Quit Puck", command=lambda: self._call("quit"))

    def _call(self, name):
        fn = self.on_menu.get(name)
        if fn:
            fn()

    def _call_arg(self, name, arg):
        fn = self.on_menu.get(name)
        if fn:
            fn(arg)

    def _click(self, _event=None):
        """A click on the done puck undoes the paste it is reporting."""
        if self.state == "done":
            self._call("undo")

    def _recording_label(self):
        if self.target_name:
            return f"Listening → {self.target_name[:20]}"
        return "Listening"

    def _show_menu(self, event):
        self._build_menu()
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    # -- dragging ----------------------------------------------------------
    def _drag_start(self, event):
        self._drag = (event.x_root - self.root.winfo_x(),
                      event.y_root - self.root.winfo_y())
        self._drag_origin = (event.x_root, event.y_root)
        self._dragged = False
        self.cancelling = False

    def _drag_move(self, event):
        if not self._drag:
            return
        dx, dy = self._drag
        if not self._dragged:
            # A tap on a trackpad carries a pixel or two of motion. Treating
            # that as a drag moved the puck, unpinned it, persisted the
            # position and swallowed the click.
            ox, oy = self._drag_origin
            if abs(event.x_root - ox) < DRAG_SLOP and abs(event.y_root - oy) < DRAG_SLOP:
                return
            self._dragged = True
        self.pos = (event.x_root - dx, event.y_root - dy)
        if self.state == "recording":
            # Dragging while live means "throw this away", not "move the puck".
            ox, oy = self._drag_origin
            travel = ((event.x_root - ox) ** 2 + (event.y_root - oy) ** 2) ** 0.5
            armed = travel >= CANCEL_TRAVEL
            if armed != self.cancelling:
                self.cancelling = armed
                if armed:
                    self._clear_card()
                    self._resize(WIDTHS["cancel"])
                else:
                    self._render_transcript(self.transcript)
                # The elapsed timer is meaningless once you are throwing it
                # away, and it collides with the longer label.
                self.canvas.itemconfig(self.timer,
                                       state="hidden" if armed else "normal")
                self.canvas.itemconfig(
                    self.label,
                    text="Release to discard" if armed else self._recording_label(),
                    fill=WARN if armed else TEXT)
                self._ink_mark(WARN if armed else LIVE)
        self.root.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def _drag_end(self, event):
        if not self._drag:
            return
        self._drag = None
        if self.cancelling:
            # A discard is not a placement: do not persist this position.
            self.cancelling = False
            self._call("cancel")
            return
        if not self._dragged:
            self._click(event)
            return
        if self.follow:                       # placing it by hand pins it
            self.follow = False
            self._build_menu()
            fn = self.on_menu.get("follow")
            if fn:
                fn(False)
        fn = self.on_menu.get("moved")
        if fn:
            fn(self.root.winfo_x(), self.root.winfo_y())

    # -- placement ---------------------------------------------------------
    def follow_foreground(self):
        """Anchor to a corner of whichever window has focus."""
        if not self.follow:
            return
        rect = _foreground_rect()
        if not rect:
            return
        left, top, right, bottom = rect
        win_w, win_h = right - left, bottom - top
        if win_w < 240 or win_h < 120:
            return
        # Reserve room for the widest state so growth never runs off the edge.
        if self.anchor.endswith("right"):
            x = right - MAX_W - FOLLOW_MARGIN
        else:
            x = left + (win_w - MAX_W) // 2
        y = top + TITLEBAR_OFFSET if self.anchor.startswith("top") \
            else bottom - H - FOLLOW_MARGIN
        vx, vy, vcx, vcy = _virtual_screen()
        x = max(vx, min(x, vx + vcx - MAX_W))
        y = max(vy, min(y, vy + vcy - H))
        self.pos = (x, y)
        self._apply_geometry()

    def set_anchor(self, anchor):
        if anchor not in ANCHORS:
            return
        self.anchor = anchor
        self._anchor_var.set(anchor)
        self._build_menu()
        fn = self.on_menu.get("anchor")
        if fn:
            fn(anchor)
        self.follow_foreground()

    def toggle_follow(self):
        self.follow = not self.follow
        self._build_menu()
        fn = self.on_menu.get("follow")
        if fn:
            fn(self.follow)
        if self.follow:
            self.follow_foreground()

    def reset_position(self):
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        # Centre on the widest state so the centring does not shift per state.
        x, y = (sw - MAX_W) // 2, sh - BOTTOM_MARGIN
        self.pos = (x, y)
        self._apply_geometry()
        fn = self.on_menu.get("moved")
        if fn:
            fn(x, y)

    def toggle_always(self):
        self.always = not self.always
        self._build_menu()
        fn = self.on_menu.get("always")
        if fn:
            fn(self.always)
        if self.always:
            self._render_idle()
            self.target_alpha = 1.0
        elif self.state == "idle":
            self.target_alpha = 0.0

    # -- state -------------------------------------------------------------
    def post(self, kind, **kw):
        self.q.put((kind, kw))

    def _render_idle(self):
        self._clear_card()
        self._resize(WIDTHS["idle"])
        self.canvas.itemconfig(self.label, text="", fill=DIM)
        self._ink_mark(DIM)
        self._set_slots(PHASE_SLOTS["idle"])
        self.canvas.itemconfig(self.timer, state="hidden")

    def _apply(self, kind, kw):
        if kind == "level":
            self.level = kw.get("value", 0.0)
            return
        if kind == "partial":
            # The transcript so far, wrapped in the card; the tail when it
            # outgrows it, since the words just said are what you check.
            if self.state == "recording" and not self.cancelling:
                self._render_transcript(kw.get("text", ""))
            return
        if kind == "target":
            self.target_name = kw.get("name", "") or ""
            if self.state == "recording" and not self.cancelling:
                # The card is already up and wide enough; only the header moves.
                self.canvas.itemconfig(self.label, text=self._recording_label())
            return
        if kind == "quit":
            self.root.quit()
            return

        self.state = kind
        # A done/error puck clears itself on a timer. If a new state lands
        # first - the next recording, say - that timer would collapse it to
        # idle a second later, so it goes with the state that set it.
        if self._fade_job is not None:
            self.root.after_cancel(self._fade_job)
            self._fade_job = None
        self._clear_card()
        if kind == "idle":
            self._render_idle()
            if not self.always:
                self.target_alpha = 0.0
            return

        self.canvas.itemconfig(self.timer,
                               state="normal" if kind == "recording" else "hidden")

        if kind == "recording":
            self.started_at = time.time()
            self.cancelling = False
            self.follow_foreground()
            self._render_transcript("")       # the card, open from the press
            self.canvas.itemconfig(self.label, text=self._recording_label(), fill=TEXT)
        elif kind == "instructing":
            self._resize(WIDTHS["instructing"])
            self.canvas.itemconfig(self.label, text=kw.get("text") or "Rewriting",
                                   fill=TEXT)
            self._ink_mark(CMD)
        elif kind == "transcribing":
            self._resize(WIDTHS["transcribing"])
            self.canvas.itemconfig(self.label, text="Transcribing", fill=TEXT)
            self._ink_mark(BUSY)
        elif kind == "done":
            txt = kw.get("text", "") or "Pasted"
            if len(txt) > LABEL_CHARS:
                txt = txt[:LABEL_CHARS - 1] + "…"
            self._resize(WIDTHS["done"])
            self.canvas.itemconfig(self.label, text=txt, fill=MUTED)
            self._ink_mark(GOOD)
            self._set_slots(PHASE_SLOTS["done"])
            self._fade_job = self.root.after(1100, lambda: self.post("idle"))
        elif kind == "error":
            # The label was set raw into a capsule fixed at 164px, so a message
            # naming a device - "No audio from SteelSeries Sonar - Microphone" -
            # ran off the right edge and was clipped by the window, leaving a
            # fragment with no ellipsis to say it was one. Grow for the long
            # ones, truncate as `done` does, and stay narrow for "No speech".
            txt = kw.get("text", "") or "No speech"
            if len(txt) > LABEL_CHARS:
                txt = txt[:LABEL_CHARS - 1] + "…"
            wide = len(txt) > ERROR_CHARS
            self._resize(WIDTHS["error_wide"] if wide else WIDTHS["error"])
            self.canvas.itemconfig(self.label, text=txt, fill=MUTED)
            self._ink_mark(LIVE)
            self._set_slots(PHASE_SLOTS["error"])
            # A device name takes longer to read than "No speech" does.
            self._fade_job = self.root.after(2600 if wide else 1500,
                                             lambda: self.post("idle"))

        self.target_alpha = 1.0

    # -- frame -------------------------------------------------------------
    def _tick(self):
        try:
            while True:
                kind, kw = self.q.get_nowait()
                self._apply(kind, kw)
        except queue.Empty:
            pass

        self.peak = max(self.level, self.peak * 0.86)

        if self.state == "recording":
            norm = min(1.0, self.peak / LEVEL_FULL)
            ink = WARN if self.peak > CLIP_LEVEL else LIVE
            if not self.cancelling:
                self._ink_mark(ink)
            base = SLOT_MIN + (SLOT_MAX - SLOT_MIN) * norm
            # Offset each row so the three slots breathe independently rather
            # than moving as one block.
            self._set_slots([
                base * (0.82 + 0.18 * math.sin(self.phase * 0.22 + i * 1.9))
                for i in range(len(SLOT_ROWS))])
            elapsed = int(time.time() - self.started_at)
            self.canvas.itemconfig(self.timer,
                                   text=f"{elapsed // 60}:{elapsed % 60:02d}")
        elif self.state in ("transcribing", "instructing"):
            # Cycle the slots in sequence, roughly one second per full pass.
            step = max(1, round(TRAVEL_MS / 33))
            active = (self.phase // step) % len(SLOT_ROWS)
            self._set_slots([SLOT_MAX if i == active else 20
                             for i in range(len(SLOT_ROWS))])

        # Whole-window alpha is all Tkinter offers, so fade in steps from here
        # rather than chaining after() calls.
        if self.alpha != self.target_alpha:
            step = 1.0 / FADE_STEPS
            if self.alpha < self.target_alpha:
                self.alpha = min(self.target_alpha, self.alpha + step)
                self.root.attributes("-alpha", self.alpha)
                self.root.deiconify()
            else:
                self.alpha = max(self.target_alpha, self.alpha - step)
                self.root.attributes("-alpha", self.alpha)
                if self.alpha <= 0.0:
                    self.root.withdraw()

        self.phase += 1
        self.root.after(33, self._tick)

    def run(self):
        self.root.mainloop()
