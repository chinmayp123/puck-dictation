"""Design tokens for Puck.

Single source of truth for every colour used by the pill (vfwidget), the
settings window (vfsettings), the tray icon (vftray) and the onboarding
wizard. Import from here; do not redeclare a colour in a surface module.

Replaces three drifted copies. What changed, and why:

  BG        The pill's #16181d and settings' #1b1e24 were never the same
            thing, so both survive with distinct names: BG is the darkest
            surface (the pill body, inset panels), SURFACE is one step up
            (window grounds).
  MUTED     Was #8b91a0 in the pill and #9aa1b1 in settings. Kept #9aa1b1:
            5.1:1 on BG versus 4.2:1, so it passes AA for small text in
            both places. #8b91a0 is retired.
  ACCENT    Was the real bug: settings called blue "ACCENT" while the pill
            called red "ACCENT". Gone as a name. Red is LIVE and means only
            "the microphone is open". Blue is BUSY and also serves as the
            settings interactive accent.
  Tray      Stopped carrying its own RGBA tuples; rgb() derives them. The
            old idle grey (138,145,160) matched nothing in either file.
  WARN      New. Clipping input, and hotkeys that misbehave in terminals.
  CMD       New, and optional - reserved for instruct-mode if that ships.
            Do not use it for a level state.
"""

# -- keying ---------------------------------------------------------------
# Registered with -transparentcolor: every pixel of exactly this value is
# see-through AND click-through. Never render it as a real colour, and never
# let a palette value drift onto it.
TRANSPARENT = "#010101"

# -- surfaces -------------------------------------------------------------
BG = "#16181d"        # pill body, inset panels inside settings
SURFACE = "#1b1e24"   # settings window ground, onboarding ground
FIELD = "#22262e"     # comboboxes, buttons, menu highlight
EDGE = "#2b2f38"      # 1px outlines, slider tracks, unlit meter segments

# -- text -----------------------------------------------------------------
TEXT = "#e6e8ec"      # primary label
MUTED = "#9aa1b1"     # secondary label, helper text
DIM = "#4a505e"       # idle ring, disabled text, flat/empty indicators

# -- state ----------------------------------------------------------------
LIVE = "#ff4d5e"      # microphone open, error
BUSY = "#60a5fa"      # transcribing; also the settings interactive accent
GOOD = "#4ade80"      # pasted, calibration pass
WARN = "#f5a524"      # clipping input, risky hotkey
CMD = "#a78bfa"       # instruct mode (unshipped) - not a level state

# -- type -----------------------------------------------------------------
FONT = "Segoe UI"
FONT_MONO = "Consolas"       # timers, RMS readouts, hotkey tokens
SIZE_PILL = 10               # pill label
SIZE_BODY = 9                # settings body
SIZE_HEAD = 9                # settings section header, bold, in BUSY
SIZE_HELP = 8                # helper text, in MUTED


def rgb(hex_colour):
    """'#ff4d5e' -> (255, 77, 94). For Pillow in vftray."""
    h = hex_colour.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def rgbf(hex_colour):
    """'#ff4d5e' -> (1.0, 0.302, 0.369). For Core Graphics in vfpanel.

    AppKit wants components in 0..1, which is the one reason vfpanel had for
    keeping its own copies of the palette. It is not a good enough reason.
    """
    return tuple(c / 255.0 for c in rgb(hex_colour))


# Tray icon inks, derived rather than declared.
TRAY = {
    "idle": rgb(MUTED),
    "recording": rgb(LIVE),
    "transcribing": rgb(BUSY),
    "done": rgb(GOOD),
    "error": rgb(LIVE),
}
