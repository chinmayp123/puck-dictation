"""Shared hotkey capture for the settings window and the onboarding wizard.

Tkinter-native, not pynput: the window binds <KeyPress>/<KeyRelease>, collects
modifiers, and resolves the first non-modifier press into pynput's
"<ctrl>+<alt>+x" string format so the daemon can parse it back.

Both windows use this. Do not write a second implementation.
"""
from pynput import keyboard

TK_MODS = {
    "Control_L": "ctrl", "Control_R": "ctrl",
    "Alt_L": "alt", "Alt_R": "alt",
    "Shift_L": "shift", "Shift_R": "shift",
    "Super_L": "cmd", "Super_R": "cmd",
}

SPECIAL = {
    "space": "space", "Return": "enter", "Tab": "tab", "Escape": "esc",
    "Scroll_Lock": "scroll_lock", "Pause": "pause", "Insert": "insert",
    "Home": "home", "End": "end", "Prior": "page_up", "Next": "page_down",
    "BackSpace": "backspace", "Delete": "delete", "Caps_Lock": "caps_lock",
    "grave": "`", "minus": "-", "equal": "=", "bracketleft": "[",
    "bracketright": "]", "backslash": "\\", "semicolon": ";",
    "apostrophe": "'", "comma": ",", "period": ".", "slash": "/",
}

# Hotkeys that misbehave, and why. See DESIGN.md section 9.
SAFE_CHOICES = ("<f13>", "<scroll_lock>", "<ctrl>+`", "<ctrl>+<alt>+;", "<f9>")


def token(keysym):
    """Tk keysym -> a pynput hotkey token, or None if unusable."""
    if keysym in SPECIAL:
        val = SPECIAL[keysym]
        return val if len(val) == 1 else f"<{val}>"
    if len(keysym) == 1 and keysym.isalnum():
        return keysym.lower()
    if keysym.startswith("F") and keysym[1:].isdigit():
        return f"<{keysym.lower()}>"
    return None


def risky(combo):
    """Why this combo will misbehave in a terminal, or None if it is fine."""
    if not combo:
        return None
    low = combo.lower()
    parts = [p.strip("<>") for p in low.split("+")]
    if "alt" in parts and "space" in parts:
        return ("Alt+Space opens the Windows window menu",
                "Held down, its auto-repeat makes terminals flicker. "
                "It is accepted, but expect trouble.")
    if "ctrl" in parts and "alt" not in parts and "shift" not in parts:
        trigger = parts[-1]
        if len(trigger) == 1 and trigger.isalpha():
            return (f"Ctrl+{trigger.upper()} types a control character in terminals",
                    "Ctrl+<letter> is a control character - Ctrl+J is a newline - "
                    "and holding it auto-repeats into whatever has focus. "
                    "It is accepted, but expect trouble.")
    return None


def valid(combo):
    """True if pynput can parse the combo back."""
    try:
        keyboard.HotKey.parse(combo)
        return True
    except Exception:
        return False


class HotkeyCaptureMixin:
    """Adds click-to-capture behaviour to a window.

    The host must provide `self.win` (a Toplevel) and `self.hotkey_var`
    (a StringVar). Override `on_hotkey_captured(combo)` to react.
    """

    _capture_held = None
    capturing = False

    def start_capture(self):
        self.capturing = True
        self._capture_held = []
        self.hotkey_var.set("listening for keys…")
        self.win.focus_force()
        self.win.bind("<KeyPress>", self._capture_press)
        self.win.bind("<KeyRelease>", self._capture_release)
        self.on_capture_state(True)

    def stop_capture(self):
        self.capturing = False
        self.win.unbind("<KeyPress>")
        self.win.unbind("<KeyRelease>")
        self.on_capture_state(False)

    def _capture_press(self, event):
        if not self.capturing:
            return
        mod = TK_MODS.get(event.keysym)
        if mod:
            if mod not in self._capture_held:
                self._capture_held.append(mod)
            return "break"
        tok = token(event.keysym)
        if not tok:
            return "break"
        combo = "+".join([f"<{m}>" for m in self._capture_held] + [tok])
        self.stop_capture()
        if valid(combo):
            self.hotkey_var.set(combo)
            self.on_hotkey_captured(combo)
        return "break"

    def _capture_release(self, event):
        mod = TK_MODS.get(event.keysym)
        if mod and self._capture_held and mod in self._capture_held:
            self._capture_held.remove(mod)

    # -- hooks -------------------------------------------------------------
    def on_capture_state(self, active):
        """Called when capture starts and stops, for border styling."""

    def on_hotkey_captured(self, combo):
        """Called with a validated combo."""
