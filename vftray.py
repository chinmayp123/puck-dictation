"""System tray icon for Puck.

pystray runs its own message loop, so this lives on a background thread while
tkinter owns the main thread. Menu callbacks fire on the tray thread - anything
touching tkinter must be marshalled back via the `schedule` callable.
"""
import threading

import pystray
import vfmark

import vfcore
from vftheme import TRAY


def _tray_size():
    """The size Windows will actually draw the icon at.

    Rendering larger and letting the shell downscale defeats the size ladder:
    the glyph would keep four slots and mush into a smudge at 16px, which is
    the exact failure the ladder exists to prevent.
    """
    try:
        import ctypes
        return max(16, min(64, ctypes.windll.user32.GetSystemMetrics(49)))
    except Exception:
        return 16


TARGET = _tray_size()


def mark(ink, phase="idle", size=TARGET, levels=None):
    """The living mark. Geometry and the size ladder live in vfmark."""
    return vfmark.render(ink, size, slots=levels, phase=phase)


def _slot_count(size):
    return vfmark.slot_count(size)


PHASE_SLOTS = vfmark.PHASE_SLOTS


def _icon_image(colour, phase="idle"):
    return mark(colour, phase=phase, size=TARGET)


class Tray:
    def __init__(self, actions, schedule, state):
        """actions: name -> callable. schedule: run a callable on the tk thread.
        state: callable returning a dict with 'status' and 'always'."""
        self.actions = actions
        self.schedule = schedule
        self.state = state
        self.icon = pystray.Icon("puck", _icon_image(TRAY["idle"], "idle"), "Puck",
                                 menu=self._menu())
        self._thread = None

    def _fire(self, name):
        def handler(icon=None, item=None):
            fn = self.actions.get(name)
            if fn:
                self.schedule(fn)
        return handler

    def _menu(self):
        return pystray.Menu(
            pystray.MenuItem(lambda item: f"Puck — {self.state().get('status', '')}",
                             None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Settings…", self._fire("settings"), default=True),
            pystray.MenuItem("Recalibrate voice…", self._fire("calibrate")),
            pystray.MenuItem("Microphone test…", self._fire("mictest")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Always show puck", self._fire("always"),
                             checked=lambda item: bool(self.state().get("always"))),
            pystray.MenuItem("Follow active window", self._fire("follow"),
                             checked=lambda item: bool(self.state().get("follow"))),
            pystray.MenuItem("Reset puck position", self._fire("reset_pos")),
            pystray.MenuItem("Open log folder", self._fire("open_folder")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Restart", self._fire("restart")),
            pystray.MenuItem("Quit", self._fire("quit")),
        )

    def set_state(self, kind):
        colour = TRAY.get(kind, TRAY["idle"])
        try:
            self.icon.icon = _icon_image(colour, phase=kind)
            self.icon.title = f"Puck — {self.state().get('status', '')}"
        except Exception:
            pass

    def flash(self, kind, seconds=1.2):
        """Show a terminal state briefly, then settle back to idle."""
        self.set_state(kind)
        timer = threading.Timer(seconds, lambda: self.set_state("idle"))
        timer.daemon = True
        timer.start()

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        try:
            self.icon.run()
        except Exception as exc:
            vfcore.log(f"tray icon failed: {exc}")

    def stop(self):
        try:
            self.icon.stop()
        except Exception:
            pass
