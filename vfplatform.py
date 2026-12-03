"""The one place Puck talks to the operating system.

Everything Win32-shaped that the app used to call inline lives behind these
functions, with a Windows and a macOS implementation. Callers get an opaque
`token` for "the window the user was typing into" and never look inside it -
on Windows it is an HWND, on macOS it is a pid plus an accessibility handle,
and those have nothing in common but the role they play.

See PORTING-MACOS.md. The macOS half needs two permissions that no code can
grant itself, both under System Settings > Privacy & Security:

    Accessibility     - synthetic keystrokes, and reading window geometry
    Input Monitoring  - the global hotkey

Grant them to whatever runs this (Terminal, iTerm, your editor). Without them
the calls do not raise; they quietly do nothing, which is the single most
confusing failure mode in this file.
"""
import os
import subprocess
import sys
import time

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

from pynput.keyboard import Key

# The chord that means copy/paste/undo. This is the whole of section 1C.
CMD = Key.cmd if IS_MAC else Key.ctrl


# ------------------------------------------------------------------- sound
_TONES = {"start": (1046, 70), "stop": (784, 70), "done": (1318, 60),
          "error": (330, 180), "ready": (880, 90)}


def _mac_tone_path(freq, ms):
    """Render a tone to a cached WAV once, then let afplay do the playing.

    macOS has no winsound.Beep. Playing through sounddevice would work but
    would open an output stream in the same process that is holding the input
    stream open, so this stays out of process.
    """
    import math
    import struct
    import tempfile
    import wave
    path = os.path.join(tempfile.gettempdir(), f"puck-{freq}-{ms}.wav")
    if os.path.exists(path):
        return path
    rate, n = 44100, int(44100 * ms / 1000)
    fade = max(1, n // 12)          # a click at each end is worse than no cue
    frames = bytearray()
    for i in range(n):
        env = min(1.0, i / fade, (n - i) / fade)
        frames += struct.pack("<h", int(0.28 * env * 32767 *
                                        math.sin(2 * math.pi * freq * i / rate)))
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(bytes(frames))
    return path


def beep(kind):
    """Non-blocking audio cue. Never raises - a missing cue must not stop work."""
    freq, ms = _TONES[kind]
    try:
        if IS_WIN:
            import threading
            import winsound
            threading.Thread(target=winsound.Beep, args=(freq, ms),
                             daemon=True).start()
        elif IS_MAC:
            subprocess.Popen(["afplay", _mac_tone_path(freq, ms)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


# ------------------------------------------------------- keyboard modifiers
# Physical key state, so a synthetic keyup is only ever sent for a modifier
# that is genuinely held. On Windows a stray Alt keyup opens the menu bar
# (vfcore's original comment); the guard is harmless on macOS and kept so both
# platforms run the same code path.
_WIN_VK = {"ctrl": (0x11,), "alt": (0x12,), "shift": (0x10,), "cmd": (0x5B, 0x5C)}
_MAC_VK = {"cmd": (55, 54), "shift": (56, 60), "alt": (58, 61), "ctrl": (59, 62)}


def modifier_down(name):
    try:
        if IS_WIN:
            import ctypes
            u = ctypes.windll.user32
            return any(u.GetAsyncKeyState(vk) & 0x8000 for vk in _WIN_VK[name])
        if IS_MAC:
            import Quartz
            return any(Quartz.CGEventSourceKeyState(
                Quartz.kCGEventSourceStateHIDSystemState, vk)
                for vk in _MAC_VK[name])
    except Exception:
        pass
    return False


def held_modifiers():
    """The pynput modifier keys that are physically down right now."""
    out = []
    for name, key in (("ctrl", Key.ctrl), ("alt", Key.alt),
                      ("shift", Key.shift), ("cmd", Key.cmd)):
        if modifier_down(name):
            out.append(key)
    return out


# ------------------------------------------------------------ hotkey keys
# ANSI virtual keycodes, for recognising the hotkey inside the event tap.
# The tap sees hardware keycodes, not characters - there is no layout lookup
# available there, and doing one would be the main-thread trap all over again.
MAC_KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8,
    "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33,
    "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "space": 49, "tab": 48, "enter": 36, "esc": 53,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98,
    "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111, "f13": 105,
    "f14": 107, "f15": 113, "f16": 106, "f17": 64, "f18": 79, "f19": 80,
}
_FLAG = {"ctrl": 0x40000, "alt": 0x80000, "shift": 0x20000, "cmd": 0x100000}


def hotkey_interceptor(trigger, mods):
    """An event-tap filter that swallows the hotkey, or None if not needed.

    pynput's listener is passive: it observes keys but lets them through. So
    holding a push-to-talk chord delivers every auto-repeat to whatever app is
    focused, and macOS beeps at each one it cannot handle - a steady clicking
    for as long as you speak. Windows never surfaced this because Ctrl+` is a
    silent no-op there.

    Returning None from the tap drops the event, so the chord reaches
    Puck and nothing else. Only the trigger key is ever dropped; the
    modifiers pass through untouched, or releasing them would look stuck to
    every other app.
    """
    if not IS_MAC:
        return None
    code = MAC_KEYCODES.get((trigger or "").lower())
    if code is None:
        return None
    want = 0
    for m in mods:
        want |= _FLAG.get(m, 0)

    def intercept(event_type, event):
        try:
            import Quartz
            kc = Quartz.CGEventGetIntegerValueField(
                event, Quartz.kCGKeyboardEventKeycode)
            if kc != code:
                return event
            if want and (Quartz.CGEventGetFlags(event) & want) != want:
                return event
            return None                    # swallow: it was ours
        except Exception:
            return event                   # never break typing on our account

    return intercept


# --------------------------------------------------------- synthetic keys
# macOS virtual keycodes. Fixed for the ANSI layout, which is all this needs:
# only copy, paste and undo are ever synthesised.
_MAC_KEYCODE = {"c": 8, "v": 9, "z": 6}
_MAC_CMD_FLAG = 0x100000                       # kCGEventFlagMaskCommand


def tap_with_cmd(char):
    """Send Cmd+<char> (macOS) or Ctrl+<char> (Windows) to the focused app.

    On macOS this deliberately does NOT go through pynput. pynput's darwin
    backend turns a character into a keycode with TSMGetInputSourceProperty,
    and HIToolbox asserts that call is on the main thread - so calling it from
    the transcription thread does not raise, it kills the process with
    SIGTRAP (dispatch_assert_queue_fail). Posting a CGEvent with a known
    keycode skips the lookup entirely and is safe from any thread, which
    matters because every paste happens off the main thread.
    """
    if IS_MAC:
        import Quartz
        code = _MAC_KEYCODE[char]
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
            Quartz.CGEventSetFlags(ev, _MAC_CMD_FLAG)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            time.sleep(0.01)
        return True
    from pynput.keyboard import Controller
    kb = Controller()
    with kb.pressed(Key.ctrl):
        kb.press(char)
        kb.release(char)
    return True


# ---------------------------------------------------------------- windows
class _Token:
    """Opaque handle for "the window dictation started in".

    Compared by identity of what it points at, never unpacked by callers.
    """
    __slots__ = ("hwnd", "pid", "app", "window", "title")

    def __init__(self, hwnd=None, pid=None, app="", window=None, title=""):
        self.hwnd, self.pid, self.app = hwnd, pid, app
        self.window, self.title = window, title

    def __repr__(self):
        return f"<window {self.title[:32]!r}>"


def _mac_focused_window(pid):
    """The AXUIElement for an app's focused window, or None if not permitted."""
    try:
        from ApplicationServices import (AXUIElementCreateApplication,
                                         AXUIElementCopyAttributeValue)
        app = AXUIElementCreateApplication(pid)
        err, win = AXUIElementCopyAttributeValue(app, "AXFocusedWindow", None)
        return win if err == 0 else None
    except Exception:
        return None


def _mac_window_title(win):
    try:
        from ApplicationServices import AXUIElementCopyAttributeValue
        err, val = AXUIElementCopyAttributeValue(win, "AXTitle", None)
        return str(val) if err == 0 and val else ""
    except Exception:
        return ""


def foreground_window():
    """(token, title) of the focused window, for remembering where to paste."""
    if IS_WIN:
        import ctypes
        u = ctypes.windll.user32
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return None, ""
        n = u.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, buf, n + 1)
        return _Token(hwnd=hwnd, title=buf.value), buf.value

    if IS_MAC:
        try:
            from AppKit import NSWorkspace
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            if app is None:
                return None, ""
            pid = int(app.processIdentifier())
            if pid == os.getpid():          # never target ourselves
                return None, ""
            name = str(app.localizedName() or "")
            win = _mac_focused_window(pid)
            # Without Accessibility there is no window title, only the app's
            # name. That is still the right label for the puck to show.
            title = _mac_window_title(win) if win is not None else ""
            return _Token(pid=pid, app=name, window=win,
                          title=title or name), title or name
        except Exception:
            return None, ""
    return None, ""


def is_foreground(token):
    """Is `token` the window/app that currently has focus?"""
    if token is None:
        return False
    if IS_WIN:
        import ctypes
        return ctypes.windll.user32.GetForegroundWindow() == token.hwnd
    if IS_MAC:
        try:
            from AppKit import NSWorkspace
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            return app is not None and int(app.processIdentifier()) == token.pid
        except Exception:
            return False
    return False


def focus_window(token):
    """Bring `token` back to the front. True if it actually got there.

    macOS activates an *application*, not a window, so a second window of the
    same app can end up in front. AXRaise fixes that when Accessibility has
    been granted; when it has not, app-level is all that is on offer and the
    text still lands in the right program.
    """
    if token is None:
        return False
    if IS_WIN:
        import ctypes
        u = ctypes.windll.user32
        hwnd = token.hwnd
        if not hwnd or not u.IsWindow(hwnd):
            return False
        if u.GetForegroundWindow() == hwnd:
            return True
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, 9)                      # SW_RESTORE
        current = u.GetWindowThreadProcessId(u.GetForegroundWindow(), None)
        ours = ctypes.windll.kernel32.GetCurrentThreadId()
        u.AttachThreadInput(ours, current, True)
        try:
            u.SetForegroundWindow(hwnd)
            u.BringWindowToTop(hwnd)
        finally:
            u.AttachThreadInput(ours, current, False)
        time.sleep(0.12)
        return u.GetForegroundWindow() == hwnd

    if IS_MAC:
        try:
            from AppKit import NSRunningApplication
            from ApplicationServices import AXUIElementPerformAction
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(
                token.pid)
            if app is None:
                return False
            if token.window is not None:
                try:
                    AXUIElementPerformAction(token.window, "AXRaise")
                except Exception:
                    pass
            # 1 << 1 is NSApplicationActivateIgnoringOtherApps.
            app.activateWithOptions_(1 << 1)
            for _ in range(12):                # activation is asynchronous
                time.sleep(0.02)
                if is_foreground(token):
                    return True
            return is_foreground(token)
        except Exception:
            return False
    return False


def foreground_rect():
    """Screen rect (l, t, r, b) of the focused window, or None.

    Used only to park the puck against the window the user is working in.
    """
    if IS_WIN:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        hwnd = u.GetForegroundWindow()
        if not hwnd or u.IsIconic(hwnd):
            return None
        r = wintypes.RECT()
        if not u.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
        return r.left, r.top, r.right, r.bottom

    if IS_MAC:
        try:
            from AppKit import NSWorkspace
            from ApplicationServices import AXUIElementCopyAttributeValue
            from ApplicationServices import AXValueGetValue, kAXValueCGPointType, kAXValueCGSizeType
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            if app is None:
                return None
            pid = int(app.processIdentifier())
            # The Windows version is safe because WS_EX_NOACTIVATE means the
            # puck can never be foreground. Tk-Aqua gives no such guarantee,
            # so the self check has to be explicit or the puck follows itself.
            if pid == os.getpid():
                return None
            win = _mac_focused_window(pid)
            if win is None:
                return None
            err, pos = AXUIElementCopyAttributeValue(win, "AXPosition", None)
            if err != 0:
                return None
            err2, size = AXUIElementCopyAttributeValue(win, "AXSize", None)
            if err2 != 0:
                return None
            import Quartz
            ok1, p = AXValueGetValue(pos, kAXValueCGPointType, None)
            ok2, s = AXValueGetValue(size, kAXValueCGSizeType, None)
            if not (ok1 and ok2):
                return None
            return int(p.x), int(p.y), int(p.x + s.width), int(p.y + s.height)
        except Exception:
            return None
    return None


def virtual_screen():
    """(x, y, width, height) covering every monitor."""
    if IS_WIN:
        import ctypes
        g = ctypes.windll.user32.GetSystemMetrics
        return g(76), g(77), g(78), g(79)
    if IS_MAC:
        try:
            from AppKit import NSScreen
            frames = [s.frame() for s in NSScreen.screens()]
            if not frames:
                return 0, 0, 1920, 1080
            x0 = min(f.origin.x for f in frames)
            y0 = min(f.origin.y for f in frames)
            x1 = max(f.origin.x + f.size.width for f in frames)
            y1 = max(f.origin.y + f.size.height for f in frames)
            return int(x0), int(y0), int(x1 - x0), int(y1 - y0)
        except Exception:
            return 0, 0, 1920, 1080
    return 0, 0, 1920, 1080


def noactivate(root):
    """Stop a Tk window from ever taking keyboard focus.

    Windows has an exact flag for this. macOS does not expose one to Tk, so
    this is best-effort and the callers that depended on the guarantee carry
    their own fallback - see PORTING-MACOS.md section 2, risk 1.
    """
    if IS_WIN:
        import ctypes
        root.update_idletasks()
        u = ctypes.windll.user32
        hwnd = u.GetParent(root.winfo_id()) or root.winfo_id()
        GWL_EXSTYLE, NOACTIVATE, TOOLWINDOW = -20, 0x08000000, 0x00000080
        style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
        u.SetWindowLongW(hwnd, GWL_EXSTYLE, style | NOACTIVATE | TOOLWINDOW)
        return True
    if IS_MAC:
        try:
            # Keeps the puck out of the window cycle and above full-screen
            # spaces. It does not stop a click from focusing it, which is why
            # paste() re-focuses the origin rather than trusting this.
            root.tk.call("::tk::unsupported::MacWindowStyle", "style",
                         root._w, "help", "noActivates")
            return True
        except Exception:
            return False
    return False


def open_path(path):
    """Reveal a file or folder in the desktop shell."""
    try:
        if IS_WIN:
            os.startfile(str(path))
        elif IS_MAC:
            subprocess.Popen(["open", str(path)])
    except Exception:
        pass


def accessibility_ok():
    """True if synthetic input and window geometry will actually work."""
    if not IS_MAC:
        return True
    try:
        from ApplicationServices import AXIsProcessTrusted
        return bool(AXIsProcessTrusted())
    except Exception:
        return False


PERMISSION_HELP = """Puck needs two macOS permissions before it can type for you.
System Settings > Privacy & Security, then add the program running Puck
(Terminal, iTerm, or your editor) to BOTH:

  Accessibility     - so it can paste, and see which window you are in
  Input Monitoring  - so the hotkey works when Puck is not in front

Quit and relaunch afterwards; a running process does not pick up a new grant."""
