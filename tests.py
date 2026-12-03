#!/usr/bin/env python
"""Regression tests for Puck's logic.

Every case here corresponds to a bug that actually shipped and was fixed. Run
with `python tests.py`; needs no microphone, no GPU and no model.
"""
import ast
import re
import sys
from pathlib import Path

import vfcore
import vfhotkey
import vftheme
import vftray
import vfwidget
import puck

HERE = Path(__file__).resolve().parent

FAILURES = []


def _colour_literals(path):
    """Hex colours held as string values in a module, ignoring prose.

    Docstrings and comments are skipped on purpose: a surface module should be
    free to name the colour it is explaining without that reading as a
    redeclaration. Only a value the code actually holds counts.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)) and body:
            first = body[0]
            if (isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                docstrings.add(id(first.value))

    pattern = re.compile(r"^#[0-9a-fA-F]{6}$")
    return {n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docstrings and pattern.match(n.value)}


def _tracked_files():
    """Filenames git has under version control, or every file if git is not
    available - the point is to catch a committed asset, not to require git."""
    import subprocess
    try:
        out = subprocess.run(["git", "ls-files"], cwd=HERE, capture_output=True,
                             text=True, timeout=10)
        if out.returncode == 0:
            return {line.strip() for line in out.stdout.splitlines() if line.strip()}
    except Exception:
        pass
    return {q.name for q in HERE.iterdir() if q.is_file()}


def inspect_source(fn):
    import inspect
    return inspect.getsource(fn)


def check(label, got, want):
    if got == want:
        print(f"  ok    {label}")
    else:
        print(f"  FAIL  {label}\n          got  {got!r}\n          want {want!r}")
        FAILURES.append(label)


def check_true(label, cond):
    check(label, bool(cond), True)


# ---------------------------------------------------------------- cleanup
def test_cleanup():
    print("\ntext cleanup")
    import inspect
    check("filler words removed",
          vfcore.clean("um so can you uh fix the login bug"),
          "So can you fix the login bug")
    check("immediate repetition collapsed",
          vfcore.clean("can you can you fix it"), "Can you fix it")
    check("stutter onset collapsed",
          vfcore.clean("th-th-that is the problem"), "That is the problem")
    check("multi-word stutter collapsed",
          vfcore.clean("w-w-we need to c-check this"), "We need to check this")
    check("silence hallucination dropped", vfcore.clean("Thank you."), "")

    # Cleanup may delete repetition and filler. It must never rename a word.
    for phrase in ("I should re-run the tests", "Send me an e-mail",
                   "X-ray the co-op", "Up-to-date docs",
                   "Set up a pre-commit hook", "A state-of-the-art model",
                   "We have to check whether the tests were passing"):
        check(f"preserved: {phrase[:34]}", vfcore.clean(phrase), phrase)

    # ...unless the user asked for it. "Kovalt", said muffled, came out
    # "Covault", "Covolt" and "Cobalt" in the log.
    r = {"Covault": "Kovalt", "Cobalt": "Kovalt", "enchrom": "in Chrome"}
    check("a persistent mishearing is replaced",
          vfcore.clean("Round two on Covault looks good", replacements=r),
          "Round two on Kovalt looks good")
    check("a capitalised key leaves the common word alone",
          vfcore.clean("the cobalt list is wrong", replacements=r),
          "The cobalt list is wrong")
    check("a lowercase key matches any case",
          vfcore.clean("Claude Enchrom took it", replacements=r), "Claude in Chrome took it")
    check("replacement is whole words only",
          vfcore.clean("Covaults is not a word", replacements=r), "Covaults is not a word")
    check("replacements apply with cleanup off",
          vfcore.clean("Covault", enabled=False, replacements=r), "Kovalt")
    check("names go at the end of the prompt, where Whisper keeps them",
          vfcore.whisper_prompt({"initial_prompt": "Dev talk.", "vocabulary": ["Kovalt", "Jahmyr"]}),
          "Dev talk. Names that come up: Kovalt, Jahmyr.")
    check("no names leaves the prompt alone",
          vfcore.whisper_prompt({"initial_prompt": "Dev talk."}), "Dev talk.")
    check("no prompt at all is None", vfcore.whisper_prompt({"vocabulary": []}), None)

    # names.txt: a column pasted out of a spreadsheet, so blanks, comments
    # and a name already in the config must all be harmless.
    import tempfile
    from pathlib import Path
    saved = vfcore.NAMES_PATH
    with tempfile.TemporaryDirectory() as d:
        vfcore.NAMES_PATH = Path(d) / "names.txt"
        check("no names file is no names", vfcore.known_names({"vocabulary": ["Jahmyr"]}), ["Jahmyr"])
        vfcore.NAMES_PATH.write_text("# family\nVikram Dasgupta\n\n  jahmyr  \nPatrick Mahomes # QB\n",
                                     encoding="utf-8-sig")   # as Notepad saves it
        check("file names follow the config's, once each, in order",
              vfcore.known_names({"vocabulary": ["Jahmyr"]}),
              ["Jahmyr", "Vikram Dasgupta", "Patrick Mahomes"])
        check("the file is read when it changes",
              "Dasgupta" in vfcore.whisper_prompt({"initial_prompt": "Dev talk."}), True)
    vfcore.NAMES_PATH = saved
    vfcore._names_file.update(stamp=None, names=[])
    # Whisper keeps the tail of its prompt, so a list it cannot hold must be
    # cut here, from the end, or the names the user put first are the ones
    # lost. A base prompt the size of the default leaves room for about
    # ten, never none, and a long list reaches the model pass instead.
    roster = [f"Player Number{i}" for i in range(80)]
    fit = vfcore.prompt_names(roster, "x" * 690)
    check_true("a roster is cut to fit the prompt", 4 <= len(fit) <= 20)
    check("the head of the list is what fits", fit, roster[:len(fit)])
    check_true("a long roster stays under Whisper's window",
               len(vfcore.whisper_prompt({"initial_prompt": "x" * 690}, roster)) < 223 * 4)
    check("a short list fits whole", vfcore.prompt_names(["Jahmyr", "Kovalt"], "x" * 690),
          ["Jahmyr", "Kovalt"])
    check("the start-up line says how many fit",
          'fit Whisper' in inspect.getsource(puck.main), True)
    check_true("names.txt is private, like config.json",
               "names.txt" in Path(".gitignore").read_text(encoding="utf-8"))
    check_true("both passes take the prompt from one place",
               "whisper_prompt(" in inspect.getsource(puck.Engine._transcribe)
               and "whisper_prompt(" in inspect.getsource(puck.Engine._preview_loop))
    check_true("both passes apply the replacements",
               inspect.getsource(puck.Engine._transcribe).count('"replacements"') == 1
               and inspect.getsource(puck.Engine._preview_loop).count('"replacements"') == 1)


def test_wer():
    print("\nword error rate")
    check("identical is zero", vfcore.word_error_rate("run npm install", "run npm install"), 0.0)
    check("one of three wrong", round(vfcore.word_error_rate("run npm install",
                                                             "run npm uninstall"), 3), 0.333)
    check("empty hypothesis is one", vfcore.word_error_rate("run npm install", ""), 1.0)


# ---------------------------------------------------------------- hotkeys
def test_hotkey_parsing():
    print("\nhotkey parsing")
    cases = {
        "<ctrl>+<alt>+<space>": ({"alt", "ctrl"}, "space"),
        "<f13>": (set(), "f13"),
        "<ctrl>+<alt>+d": ({"alt", "ctrl"}, "d"),
        "<scroll_lock>": (set(), "scroll_lock"),
        "<ctrl>+`": ({"ctrl"}, "`"),
    }
    for combo, (mods, trigger) in cases.items():
        w = puck.HotkeyWatcher(combo, lambda: None)
        check(f"parse {combo}", (w.mods, w.trigger), (mods, trigger))

    # Punctuation reports char=None under a modifier; only the vk survives.
    check("backtick recovered from vk 192", puck.OEM_VK.get(192), "`")
    check("semicolon recovered from vk 186", puck.OEM_VK.get(186), ";")


def test_hotkey_advice():
    print("\nhotkey risk advice")
    check_true("ctrl+letter flagged", vfhotkey.risky("<ctrl>+j") is not None)
    check_true("alt+space flagged", vfhotkey.risky("<ctrl>+<alt>+<space>") is not None)
    check_true("ctrl+backtick is fine", vfhotkey.risky("<ctrl>+`") is None)
    check_true("f13 is fine", vfhotkey.risky("<f13>") is None)
    for combo in vfhotkey.SAFE_CHOICES:
        check_true(f"safe choice parses: {combo}", vfhotkey.valid(combo))
        check_true(f"safe choice unflagged: {combo}", vfhotkey.risky(combo) is None)
    check("tk keysym grave -> backtick", vfhotkey.token("grave"), "`")
    check("tk keysym F9", vfhotkey.token("F9"), "<f9>")


# ---------------------------------------------------------------- geometry
def test_capsule():
    print("\npuck geometry")
    pts = vfwidget._capsule_points(44, 44, 22)
    xs, ys = pts[0::2], pts[1::2]
    check_true("closed shape has points", len(pts) >= 8)
    check_true("stays inside the box", min(xs) >= 0.9 and max(xs) <= 43.1)

    # At 44x44 with r=22 the naive rounded-rect degenerates into a squircle.
    # A true circle has every point equidistant from the centre.
    cx = cy = 22.0
    radii = [((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 for x, y in zip(xs, ys)]
    spread = max(radii) - min(radii)
    check_true(f"idle puck is a circle (radius spread {spread:.2f} < 0.5)", spread < 0.5)

    wide = vfwidget._capsule_points(268, 44, 22)
    wxs = wide[0::2]
    check_true("wide capsule spans its width", max(wxs) > 260)


def test_widths():
    print("\npuck states")
    states = {"idle", "recording", "transcribing", "done", "error"}
    check_true("every state has a width", states <= set(vfwidget.WIDTHS))
    # Extra entries are layout variants, not states; keep the set closed so a
    # typo cannot quietly introduce a width nothing ever uses.
    check("only known layout variants beyond the states",
          sorted(set(vfwidget.WIDTHS) - states),
          ["cancel", "error_wide", "instructing", "partial", "recording_target"])
    # The idle puck is a near-circle: 46 wide against a 44 height, so the
    # 28px mark sits inside it with even margins.
    check_true("idle puck is roughly circular",
               abs(vfwidget.WIDTHS["idle"] - vfwidget.H) <= 4)
    check("MAX_W covers the widest layout", vfwidget.MAX_W, max(vfwidget.WIDTHS.values()))
    check_true("anchors are all known",
               set(vfwidget.ANCHOR_LABELS) == set(vfwidget.ANCHORS))


# ---------------------------------------------------------------- theme
def test_mark_in_puck():
    """The puck, the tray icon and the app icon must be the same drawing."""
    print()
    print("puck glyph")
    import inspect
    for name in ("_build_mark", "_ink_mark", "_set_slots", "_m"):
        check_true(f"Widget.{name} exists", callable(getattr(vfwidget.Widget, name, None)))
    check("the puck has three slots", len(vfwidget.SLOT_ROWS), 3)
    check("slot rows match the mark geometry", vfwidget.SLOT_ROWS, (52, 86, 120))
    check("slot length range", (vfwidget.SLOT_MIN, vfwidget.SLOT_MAX), (16, 52))
    check("still phases cover idle, done and error",
          sorted(vfwidget.PHASE_SLOTS), ["done", "error", "idle"])
    check("done fills every slot", vfwidget.PHASE_SLOTS["done"],
          (vfwidget.SLOT_MAX,) * 3)
    check("error is a single stub on the middle row",
          vfwidget.PHASE_SLOTS["error"], (0, 14, 0))
    # The ring is gone; nothing should still reference it.
    src = inspect.getsource(vfwidget)
    check_true("no leftover ring items", "self.sweep" not in src and "self.dot" not in src)


def test_theme():
    print("\ndesign tokens")
    check_true("ACCENT is retired", not hasattr(vftheme, "ACCENT"))
    check("tray inks cover every state",
          sorted(vftheme.TRAY),
          ["done", "error", "idle", "recording", "transcribing"])
    check("rgb() converts", vftheme.rgb("#ff4d5e"), (255, 77, 94))
    check("rgbf() converts", tuple(round(c, 3) for c in vftheme.rgbf("#ff4d5e")),
          (1.0, 0.302, 0.369))

    # vftheme exists because three surface modules had each grown their own
    # drifted copy of the palette. vfpanel then did it a fourth time, in float
    # form for Core Graphics, and every value was slightly wrong.
    #
    # Inspect string *values*, not raw text: these files are allowed to name a
    # colour in a comment - explaining the drift is part of how it stays fixed
    # - but not to hold one. vfpanel cannot be imported here at all, it needs
    # AppKit, so parsing is also the only way to reach it from Windows.
    for mod in ("vfwidget.py", "vfsettings.py", "vfonboard.py", "vftray.py",
                "vfpanel.py", "vfmark.py"):
        path = HERE / mod
        if not path.exists():
            continue
        check(f"{mod} declares no colour of its own",
              sorted(_colour_literals(path)), [])

    panel = (HERE / "vfpanel.py")
    if panel.exists():
        src = panel.read_text(encoding="utf-8")
        check_true("vfpanel takes its palette from vftheme",
                   "import vftheme" in src and "vftheme.rgbf(" in src)
    check_true("transparent key is not a palette colour",
               vftheme.TRANSPARENT not in
               {vftheme.BG, vftheme.SURFACE, vftheme.FIELD, vftheme.EDGE,
                vftheme.TEXT, vftheme.MUTED, vftheme.DIM, vftheme.LIVE,
                vftheme.BUSY, vftheme.GOOD, vftheme.WARN})


def test_logo_ladder():
    print("\nlogo size ladder")
    check("256 keeps four slots", vftray._slot_count(256), 4)
    check("64 drops to three", vftray._slot_count(64), 3)
    check("32 drops to two", vftray._slot_count(32), 2)
    check("16 goes solid", vftray._slot_count(16), 0)
    check_true("tray renders at the real icon size, not larger",
               vftray.TARGET <= 64)
    check("every phase has slot lengths",
          sorted(vftray.PHASE_SLOTS),
          ["done", "error", "idle", "recording", "transcribing"])
    for phase in vftray.PHASE_SLOTS:
        img = vftray.mark(vftheme.TRAY[phase], phase=phase, size=64)
        check_true(f"{phase} renders non-empty", img.getbbox() is not None)


def test_wiring():
    """Catch the failure mode that actually bit: a silently missing hook.

    A method referenced from a menu, a binding or a posted state does not fail
    at import - it fails at the moment the user triggers it, and the surface
    just renders wrong. `_recording_label` went missing exactly this way and
    the recording puck drew with no label at all.
    """
    import inspect
    import re
    print("\nwiring")

    for name in ("_click", "_recording_label", "_call", "_call_arg",
                 "_drag_start", "_drag_move", "_drag_end", "_show_menu",
                 "_build_menu", "_render_idle", "_resize", "_apply", "_tick",
                 "follow_foreground", "set_anchor", "toggle_follow",
                 "toggle_always", "reset_position", "post", "run"):
        check_true(f"Widget.{name} exists", callable(getattr(vfwidget.Widget, name, None)))

    for name in ("start", "stop", "cancel", "undo_last", "paste_recent",
                 "on_hotkey_press", "on_hotkey_release", "_preview_loop",
                 "_apply_instruction", "_snapshot"):
        check_true(f"Engine.{name} exists", callable(getattr(puck.Engine, name, None)))

    # Tk reports the geometry it has already processed, which lags a geometry()
    # call made moments earlier. Re-reading it during a resize snapped the puck
    # back to its previous position, undoing follow-the-focused-window.
    resize_src = (inspect.getsource(vfwidget.Widget._reshape)
                  + inspect.getsource(vfwidget.Widget._place))
    check_true("resize uses the tracked position", "self.pos" in resize_src)
    # Match a call, not the word - the explanatory comment mentions winfo_x.
    check_true("resize does not re-read Tk geometry",
               "winfo_x()" not in resize_src and "winfo_y()" not in resize_src)
    for name, fn in (("follow_foreground", vfwidget.Widget.follow_foreground),
                     ("reset_position", vfwidget.Widget.reset_position),
                     ("_drag_move", vfwidget.Widget._drag_move)):
        check_true(f"{name} records the new position",
                   "self.pos = " in inspect.getsource(fn))

    # Every state the daemon posts must be handled by the puck.
    daemon = inspect.getsource(puck)
    posted = set(re.findall(r'\.post\("([a-z_]+)"', daemon))
    handled = set(re.findall(r'kind == "([a-z_]+)"', inspect.getsource(vfwidget.Widget._apply)))
    unhandled = posted - handled
    check("every posted state is handled by the puck", sorted(unhandled), [])

    # Every callback the puck looks up must be supplied by the daemon.
    widget_src = inspect.getsource(vfwidget)
    wanted = set(re.findall(r'_call(?:_arg)?\("([a-z_]+)"', widget_src))
    wanted |= set(re.findall(r'on_menu\.get\("([a-z_]+)"\)', widget_src))
    block = daemon[daemon.index("actions = {"):]
    block = block[:block.index("\n    }")]
    provided = set(re.findall(r'"([a-z_]+)":', block))
    # Some hooks are merged in where the Widget is constructed rather than
    # living in the actions dict, so count that site too.
    merged = daemon[daemon.index("Widget(cfg, on_menu={"):]
    merged = merged[:merged.index("})") + 2]
    provided |= set(re.findall(r'"([a-z_]+)":', merged))
    missing = wanted - provided
    check("every puck callback is provided by the daemon", sorted(missing), [])


def test_instruct():
    print("\ninstruct mode")
    check_true("off by default", vfcore.DEFAULTS["instruct_mode"] is False)
    import inspect
    import vfinstruct
    # Both features call the backend through _ask, so one site to check.
    src = inspect.getsource(vfinstruct._ask)
    # `claude` is a .cmd shim on Windows; cmd.exe truncates an argv string at
    # its first newline, so the prompt must not travel as an argument.
    check_true("prompt goes on stdin, not argv", "input=prompt" in src)
    check_true("prompt is not passed as an argument", '"-p", prompt' not in src)
    check_true("backend call is bounded by a timeout", "timeout=TIMEOUT" in src)
    for name in ("rewrite", "repair"):
        check_true(f"{name} goes through _ask",
                   "_ask(" in inspect.getsource(getattr(vfinstruct, name)))
    # --bare answers "Not logged in": it skips the stored OAuth login along
    # with everything else, so a start-up that looks fast in --help is a
    # rewrite that never happens.
    check_true("backend is not started with --bare", "--bare" not in vfinstruct.FAST_FLAGS)
    check_true("backend loads no MCP servers", "--strict-mcp-config" in vfinstruct.FAST_FLAGS)
    check_true("backend skips plugins", "--setting-sources" in vfinstruct.FAST_FLAGS)
    sel = inspect.getsource(vfcore.read_selection)
    # Ctrl+C with nothing selected is a no-op, so a stale clipboard would
    # otherwise be mistaken for the user's selection.
    check_true("empty selection cannot read as stale clipboard", "sentinel" in sel)


def test_shortcut_icon():
    """You can click it, and clicking it starts something."""
    print()
    print("shortcut and launch")
    import tempfile
    from pathlib import Path

    import vfmark
    import vftheme

    # Nothing about the mark may be committed as an image: a checked-in .ico
    # would be a second drawing, free to drift from this one.
    tracked = _tracked_files()
    check("no image of the mark is committed",
          sorted(q.name for pattern in ("*.ico", "puck*.png")
                 for q in HERE.glob(pattern) if q.name in tracked), [])

    # Windows picks an entry by size, so every one it asks for must be there.
    out = Path(tempfile.gettempdir()) / "puck_icon_test.ico"
    vfmark.write_ico(out, vftheme.rgb(vftheme.TEXT), vftheme.rgb(vftheme.BG))
    from PIL import Image
    with Image.open(out) as im:
        have = sorted(w for w, _h in im.ico.sizes())
    check("every declared size is in the file", have, sorted(vfmark.ICON_SIZES))
    out.unlink(missing_ok=True)

    # The reason write_ico draws each size instead of passing Pillow `sizes=`:
    # resampling one image would put four rungs at 16px, which is the striped
    # smudge slot_count() exists to prevent.
    rungs = {n: vfmark.slot_count(n) for n in vfmark.ICON_SIZES}
    check("the ladder still varies across icon sizes",
          sorted(set(rungs.values())), [0, 2, 3, 4])
    check("16px is a solid capsule", rungs[16], 0)
    check("256px carries four rungs", rungs[256], 4)
    src = inspect_source(vfmark.write_ico)
    check_true("each size is drawn, not resampled", "append_images" in src)

    # An opaque ground is the whole difference from the tray glyph, and the
    # reason it exists: TEXT ink alone is invisible on a light Explorer window.
    icon = vfmark.icon(64, vftheme.rgb(vftheme.TEXT), vftheme.rgb(vftheme.BG))
    corner = icon.getpixel((32, 32))
    check_true(f"the ground is opaque behind the mark ({corner})", corner[3] == 255)
    check_true("and the corners are rounded away",
               icon.getpixel((0, 0))[3] == 0)

    # A key editor takes one PNG, drawn at the key's own size so the glyph is
    # on the rung it will be seen at - not a big image shrunk past the ladder.
    key = Path(tempfile.gettempdir()) / "puck_key_test.png"
    vfmark.write_png(key, vftheme.rgb(vftheme.TEXT), vftheme.rgb(vftheme.BG))
    with Image.open(key) as im:
        check("the key image is drawn at the key's size",
              im.size, (vfmark.KEY_SIZE, vfmark.KEY_SIZE))
        check_true("with the same opaque ground",
                   im.convert("RGBA").getpixel((vfmark.KEY_SIZE // 2,) * 2)[3] == 255)
    key.unlink(missing_ok=True)

    # A shortcut launches pythonw.exe, which hands the process no standard
    # streams: sys.stdout and sys.stderr are both None. faulthandler.enable()
    # is the first thing that writes to one, so it raised "sys.stderr is None"
    # and the daemon vanished before it could log why. puckctl redirects and so
    # never saw it; a .lnk cannot redirect, so the Start Menu entry and "Start
    # Puck at login" both died silently every time.
    src = (HERE / "puck.py").read_text(encoding="utf-8")
    guard = src.find("if sys.stdout is None or sys.stderr is None:")
    check_true("puck.py gives itself streams under pythonw", guard != -1)
    # Compare whole lines, not string positions: the comment above the guard
    # names the call while explaining it, so searching the file for the bare
    # string finds the prose first. Third time in this file.
    lines = src.splitlines()
    at = lambda pre: next(i for i, ln in enumerate(lines) if ln.startswith(pre))
    check_true("before anything writes to one",
               at("if sys.stdout is None") < at("faulthandler.enable()"))
    tail = src[guard:guard + 800]
    for stream in ("sys.stdout", "sys.stderr"):
        check_true(f"{stream} is replaced when it is None",
                   f"if {stream} is None:" in tail)
    # vfcore.log() prints every line it writes, so a single sink would fill
    # puck.err on a healthy run - and puckctl points the user at that file for
    # the reason a start failed.
    check_true("stdout and stderr go to different files",
               '"puck.out"' in tail and '"puck.err"' in tail)
    # Only when they are missing: puckctl still redirects to real files, and
    # reopening over those would strand its output where nothing reads it.
    assignments = [i for i in range(len(src))
                   if src.startswith("sys.stdout = ", i)
                   or src.startswith("sys.stderr = ", i)]
    check("the streams are assigned in one place only", len(assignments), 2)
    check_true("and only under the guard",
               all(i > guard for i in assignments))


def test_no_audio_message():
    """A dead microphone has to say so, legibly, when it is reached for."""
    print()
    print("no-audio message")
    import inspect

    # It is reported when the hotkey is used and at no other time. A startup
    # probe would open the microphone on every launch to announce a problem
    # nobody had gone looking for yet.
    load = inspect.getsource(puck.Engine.load_model)
    check_true("startup does not touch the microphone",
               "probe" not in load and "mic" not in load)
    finish = inspect.getsource(puck.Engine._finish)
    check_true("the dictation path is what reports it",
               "no_audio_label" in finish)

    # And it clears itself, like every other error. It is a report about an
    # attempt, not a condition pinned to the screen until dismissed.
    apply_src = inspect.getsource(vfwidget.Widget._apply)
    error = apply_src[apply_src.index('kind == "error"'):]
    check_true("the message fades on its own", "self.root.after(" in error)

    # The label was set raw into a capsule fixed at 164px, so anything longer
    # ran off the right edge and the window clipped it - you got a fragment,
    # with no ellipsis to say it was one.
    check_true("the error label is truncated", "LABEL_CHARS" in error)
    check_true("and grows for the long ones", "error_wide" in error)
    check_true("error_wide is wider than error",
               vfwidget.WIDTHS["error_wide"] > vfwidget.WIDTHS["error"])

    # Every existing message stays in the narrow pill; only one that names a
    # device earns the wide one. 164px leaves 105px of room and "Nothing
    # captured" measures 103, so the bar is where the capsule actually ends.
    daemon = inspect.getsource(puck)
    posted = set(re.findall(r'post\("error", text="([^"]+)"', daemon))
    check_true(f"{len(posted)} fixed error messages found", len(posted) >= 6)
    too_long = sorted(m for m in posted if len(m) > vfwidget.ERROR_CHARS)
    check("all of them fit the narrow pill", too_long, [])

    label = puck.no_audio_label("SteelSeries Sonar - Microphone ")
    check("the device name is the message", label, "No mic — SteelSeries Sonar")
    check_true("which takes the wide pill", len(label) > vfwidget.ERROR_CHARS)
    long_name = "Realtek High Definition Audio - Microphone Array"
    check_true("a long device name still fits",
               len(puck.no_audio_label(long_name)) <= vfwidget.LABEL_CHARS)
    check("no device at all is named as such",
          puck.no_audio_label(None), "No microphone found")

    # One bar for "no audio", named once. A second literal would drift.
    check_true("the silence threshold lives in vfcore",
               isinstance(vfcore.SILENT_PEAK, float))
    check_true("the recording check uses it", "vfcore.SILENT_PEAK" in finish)

    # macOS has its own puck, and its own copy of this decision.
    panel = (HERE / "vfpanel.py").read_text(encoding="utf-8")
    check_true("the macOS panel grows too", '"error_wide"' in panel)
    check("both pucks agree on the bar", puck.no_audio_label(None) and
          re.search(r"ERROR_CHARS = (\d+)", panel).group(1),
          str(vfwidget.ERROR_CHARS))


def test_live_preview():
    """The preview may lag, but it may never rewrite itself."""
    print()
    print("live preview")
    import inspect

    # Loose comparison, or the prefix stalls on the first word forever: passes
    # disagree about case and trailing punctuation constantly.
    check("case and edge punctuation are not disagreements",
          vfcore.agreed_words("the quick brown fox", "The quick, brown dog"), 3)
    check("agreement stops at the first real difference",
          vfcore.agreed_words("commit these changes", "commit those changes"), 1)
    check("nothing to agree with yet", vfcore.agreed_words("", "anything"), 0)

    # A real run. Each pass re-decodes a longer clip, and each invents an
    # ending for audio that stops mid-sentence - "git status." became "git
    # status and commit" one pass later. That churn is what threw the reader.
    passes = [
        "Can you check the git",
        "Can you check the git status.",
        "Can you check the git status and commit",
        "Can you check the git status and commit these changes.",
        "Can you check the git status and commit these changes to main.",
    ]
    shown, previous, history = "", "", []
    for text in passes:
        shown = vfcore.settle_preview(previous, text, shown)
        previous = text
        history.append(shown)

    # The property that matters, stated directly: every state the reader sees
    # is a prefix of the next one. Nothing on screen is ever taken back.
    rewrites = [(a, b) for a, b in zip(history, history[1:]) if not b.startswith(a)]
    check("no state is ever rewritten", rewrites, [])
    check_true("and the text only grows",
               all(len(b) >= len(a) for a, b in zip(history, history[1:])))
    check("the invented endings never appear",
          [h for h in history if h.endswith(".")], [])
    check("it settles behind the newest pass, not on it",
          history[-1], "Can you check the git status and commit these changes")

    # A pass that says less than is already on screen must not shorten it.
    check("a shorter later pass cannot un-say anything",
          vfcore.settle_preview("one two three", "one two", "one two three"),
          "one two three")

    src = inspect.getsource(puck.Engine._preview_loop)
    check_true("the preview is cleaned like the final text",
               "vfcore.clean(" in src)
    # Whisper transcribes the prompt itself when the clip is too short, which
    # is why the final pass guards it - the preview needs the same guard.
    check_true("the preview gets the vocabulary prompt", "whisper_prompt(" in src)
    check_true("guarded on duration, as the final pass is",
               "PROMPT_MIN_SECONDS" in src)

    # The preview is a reading aid and nothing else. If it could reach the
    # clipboard, showing unconfirmed text would be a correctness bug rather
    # than a legibility one.
    # Outside the loop that maintains it, nothing may even look at it.
    daemon = inspect.getsource(puck).replace(src, "")
    reads = [ln.strip() for ln in daemon.splitlines()
             if "self.partial" in ln and "self.partial =" not in ln]
    check("the preview is never read back into anything", reads, [])


def test_corrections():
    """Spoken self-corrections. The gate is a regex; the repair is a model.

    Each positive below was dictated into Puck and pasted verbatim, correction
    phrase and all. Each negative was also dictated, and is an instruction to
    a coding assistant that merely contains a word a retraction might use -
    a false positive here sends a dictation on a round-trip it did not need.
    """
    print("\ncorrections")
    import inspect
    import vfinstruct
    check_true("off by default", vfcore.DEFAULTS["repair_corrections"] is False)

    for phrase in (
        "I believe we have a better option in that Marlowe redesign page, "
        "oh sorry, not Marlowe, Covault redesign.",
        "I'm soon... we need to look at... nevermind.",
        "Actually nevermind, scrap that. I like the all faces",
        "Use the red one, no wait, the blue one",
        "Put it in the header, scratch that, the footer",
        "Call it fetchUser, I meant fetchAccount",
    ):
        check_true(f"caught: {phrase[:40]}", vfcore.has_correction(phrase))

    for phrase in (
        "Is there a way to cancel it on the website?",
        "Wait for the build to finish, then ignore it if it fails",
        "I mean, if you think that it is not going to affect the renderings",
        "Do you still see what I mean? It's still very crowded.",
        "I'm going to cancel the scheduling too.",
        "Forget it, just ship.",
        "We have to check whether the tests were passing",
    ):
        check_true(f"ignored: {phrase[:40]}", not vfcore.has_correction(phrase))

    # The model may only take words away. Anything that grew is it talking.
    ok = vfinstruct.plausible_repair
    check_true("shorter answer accepted",
               ok("Use the red one, no wait, the blue one", "Use the blue one."))
    check_true("slightly longer replacement word accepted",
               ok("Call it fetchUser, I meant fetchAccount", "Call it fetchAccount"))
    check_true("preamble rejected",
               not ok("Use the blue one", "Here is the corrected text: Use the blue one"))
    # The guard once rejected the model's correct answer here because the
    # dictation itself begins with "I" and the check looked for a model
    # speaking in the first person. Judge the words added, not the opening.
    check_true("dictation that opens with I is accepted",
               ok("I believe we have a better option in that Marlowe redesign "
                  "page, oh sorry, not Marlowe, Covault redesign.",
                  "I believe we have a better option in that Covault "
                  "redesign page."))
    check_true("explanation rejected",
               not ok("Use the blue one", "I could not tell what was cancelled, "
                      "so I left the text as it was."))
    check_true("empty answer rejected", not ok("Use the blue one", ""))
    # Seen from the small model: the substitution made, the retraction left
    # behind. Pasting that is worse than pasting the dictation as spoken.
    check_true("half-applied correction rejected",
               not ok("I believe we have a better option in that Marlowe redesign "
                      "page, oh sorry, not Marlowe, Covault redesign.",
                      "I believe we have a better option in that Covault redesign "
                      "page, oh sorry, not Marlowe, Covault redesign."))
    check_true("leading retraction kept for the reader",
               ok("Actually nevermind, scrap that. I like the all faces.",
                  "Actually nevermind, scrap that. I like the all faces."))

    # The rule that keeps a leading "scratch that" - the one aimed at the
    # previous dictation - must be in the prompt, or the model deletes the
    # one word that told the reader the earlier message was withdrawn.
    check_true("prompt keeps a correction aimed at earlier text",
               "BEFORE this" in vfinstruct.REPAIR_PROMPT)
    check_true("prompt forbids tidying the rest",
               "Change nothing else" in vfinstruct.REPAIR_PROMPT)

    # The repair is the only step that can change meaning, so what it replaced
    # must be logged beside it, the way `raw was:` already is for cleanup.
    src = (inspect.getsource(puck.Engine._transcribe)
           + inspect.getsource(puck.Engine._deliver))
    check_true("replaced text is logged", "} from: {spoken}" in src)
    check_true("repair is gated by the flag", 'cfg.get("repair_corrections")' in src)
    check_true("repair is gated by the regex", "has_correction(" in src)
    check_true("instruction speech is not repaired", "not self.instruct" in src)
    check_true("short clips skip the model pass", "seconds >= PROMPT_MIN_SECONDS" in src)


def test_polish():
    """The always-on pass: a local model over every dictation.

    It is local or it does not run. The guard is what makes a 3B model safe
    to put in front of a prompt: the two failures that cost the user - an
    invented name and an invented number - are each a hard rule.
    """
    print("\npolish")
    import inspect
    import vfinstruct
    check_true("off by default", vfcore.DEFAULTS["polish_always"] is False)
    for key in ("polish_model", "ollama_url", "normalize"):
        check_true(f"{key} has a default", key in vfcore.DEFAULTS)
    # Measured: 2.4s wall against 0.1s of server time, every request, until
    # the name was replaced with the address.
    check_true("ollama is addressed by IP, not localhost",
               "localhost" not in vfcore.DEFAULTS["ollama_url"])

    # The user's names are the one exception to "never a new capitalised
    # word": "Jamir Gibbs" is what Whisper hears when Jahmyr is not in its
    # prompt, and "does Gupta" is a surname it has never seen.
    names = ["Jahmyr Gibbs", "Vikram Dasgupta", "Kovalt"]
    ok = vfinstruct.plausible_polish
    check_true("a listed name may replace a mishearing",
               ok("Call Jamir Gibbs about it", "Call Jahmyr Gibbs about it", names))
    check_true("a listed surname may replace the words it was heard as",
               ok("Ask does Gupta to send the sheet", "Ask Dasgupta to send the sheet", names))
    check_true("a possessive of a listed name is still the name",
               ok("Check Jamir's sheet", "Check Jahmyr's sheet", names))
    check_true("without the list that is still an invented name",
               not ok("Call Jamir Gibbs about it", "Call Jahmyr Gibbs about it"))
    check_true("a name off the list is still an invented name",
               not ok("Round two on Covault looks good", "Round two on Covenant looks good", names))
    check_true("a listed name may not appear where nothing was said",
               not ok("Send the sheet today", "Send Jahmyr the sheet today", names))
    # The model did each of these once. A dropped filler is not room for a
    # name, and a listed name is not a substitute for a different person.
    check_true("a dropped filler does not make room for a name",
               not ok("Send, um, the sheet today", "Send Jahmyr the sheet today", names))
    check_true("a listed name may not replace an unrelated word",
               not ok("Ask Bob to send it", "Ask Jahmyr to send it", names))
    check_true("a split surname joined back is earned",
               ok("Tell does Gupta that Gibbs is out", "Tell Dasgupta that Gibbs is out", names))
    check_true("a surname filled out to the listed full name passes",
               ok("Ask does Gupta to send the sheet", "Ask Vikram Dasgupta to send the sheet", names))
    check_true("a name written for a different name is earned",
               ok("Tell Vic Rum to push it", "Tell Vikram to push it", names))
    # The model wrote "Kovalt Gibbs" for a spoken "Jamir Gibbs" when
    # Jahmyr was off the list: a listed name forced onto a word that sounds
    # nothing like it.
    check_true("a listed name forced onto an unlike word is refused",
               not ok("Call Jamir Gibbs about it", "Call Kovalt Gibbs about it", names))
    check_true("a mishearing is matched by sound, not spelling",
               vfinstruct._earned("lakshmi", ["luxmi"]) and vfinstruct._earned("shai", ["shy"]))
    # Said the surname, got the full name: the first name comes back out,
    # and the sentence closes up behind it.
    check("the words of a name that were not said come out",
          vfinstruct.trim_unsaid("Ask does Gupta to send it", "Ask Vikram Dasgupta to send it", names),
          ("Ask Dasgupta to send it", ["vikram"]))
    check("a first name that was said stays",
          vfinstruct.trim_unsaid("Ask Vic Ram does Gupta to send it", "Ask Vikram Dasgupta to send it", names),
          ("Ask Vikram Dasgupta to send it", []))
    check("no stray space is left before the full stop",
          vfinstruct.trim_unsaid("Tell Jamir.", "Tell Jahmyr Gibbs.", names)[0], "Tell Jahmyr.")
    check_true("polish takes the unsaid words back out",
               "trim_unsaid(text, out, names)" in inspect.getsource(vfinstruct.polish))
    # "Claude in Chrome" is in the user's list. "in" is not a name, and an
    # ordinary polish that writes it must not be held to the name rule.
    check_true("a small word inside a listed name is not a name",
               ok("put it, um, the sheet", "put it in the sheet", ["Claude in Chrome"]))
    check_true("nor is it trimmed",
               vfinstruct.trim_unsaid("put it, um, the sheet", "put it in the sheet", ["Claude in Chrome"])
               == ("put it in the sheet", []))
    check_true("the prompt's own example names are not anyone's",
               "Jahmyr" not in vfinstruct.POLISH_NAMES and "Dasgupta" not in vfinstruct.POLISH_NAMES)
    check_true("the prompt carries the names only when there are some",
               vfinstruct.polish_system([]) == vfinstruct.POLISH_SYSTEM
               and "Vikram Dasgupta" in vfinstruct.polish_system(names))
    psrc = inspect.getsource(vfinstruct.polish)
    check_true("polish prompts and judges with the same list",
               "polish_system(names)" in psrc and "plausible_polish(text, out, names)" in psrc)

    src = inspect.getsource(puck.Engine._transcribe)
    # Always-on must never become five seconds per sentence through the CLI.
    check_true("always-on pass requires the local backend",
               'cfg.get("polish_always") and vfinstruct.local_available' in src)
    local = inspect.getsource(vfinstruct._ask_local)
    check_true("local call is bounded by a timeout", "timeout=timeout" in local)
    # Measured max 0.8s. A contended GPU must cost at most a couple of
    # seconds before the dictation is pasted as spoken.
    check_true("local timeout is short", vfinstruct.LOCAL_TIMEOUT <= 2)
    # ...for a sentence. The model says the whole dictation back, so a
    # 90-word ramble that timed out at 2s gets the time it needs, capped.
    check("a sentence gets the short timeout",
          vfinstruct.local_timeout("push these changes"), vfinstruct.LOCAL_TIMEOUT + 0.1)
    check_true("a ramble gets longer", vfinstruct.local_timeout("word " * 90) >= 4.5)
    check("a stuck server cannot hold a paste for long",
          vfinstruct.local_timeout("word " * 1000), vfinstruct.LOCAL_TIMEOUT_MAX)
    # The CLI repair runs when the local model declined a dictation that has
    # a retraction in it - not instead of it, and not only when it is absent.
    check_true("CLI repair follows a declined local polish",
               src.index("vfinstruct.polish(") < src.index("vfinstruct.repair(")
               and "if (not how and" in src)
    # keep_alive=-1 outlives the process unless something lets go.
    check_true("model is released on quit",
               "release_local(" in inspect.getsource(puck.main))
    check_true("local call keeps the model resident", '"keep_alive": -1' in local)
    check_true("local call is deterministic", '"temperature": 0' in local)
    check_true("local call caps generation", '"num_predict"' in local)
    probe = inspect.getsource(vfinstruct.local_available)
    check_true("probe is short and cached", "LOCAL_PROBE_TIMEOUT" in probe
               and "LOCAL_PROBE_TTL" in probe)
    # The cloud model's credits ran out and seven dictations in a row each
    # paid for a 402. A refusal is not an outage: it holds for minutes.
    saved = dict(vfinstruct._local_probe)
    import time
    vfinstruct._local_probe.update(at=time.time(), ok=True, url="http://127.0.0.1:1", hold=0.0)
    check_true("an answering server is available", vfinstruct.local_available({"ollama_url": "http://127.0.0.1:1"}))
    vfinstruct.hold_local(402, "polish")
    check_true("a refusal stands the pass down", not vfinstruct.local_available({"ollama_url": "http://127.0.0.1:1"}))
    check_true("for minutes, not seconds", vfinstruct.LOCAL_HOLD >= 300)
    check_true("payment, auth and forbidden are refusals; a typo is not",
               all(c in vfinstruct.REFUSED for c in (401, 402, 403)) and 404 not in vfinstruct.REFUSED)
    vfinstruct._local_probe.update(saved)
    check_true("prompt preserves names and terms",
               "Copy them exactly" in vfinstruct.POLISH_SYSTEM)
    check_true("prompt keeps a leading retraction",
               "keep it" in vfinstruct.POLISH_SYSTEM)

    ok = vfinstruct.plausible_polish
    check_true("filler removal accepted",
               ok("Um, so can you, uh, check the git status and, like, commit it?",
                  "So can you check the git status and commit it?"))
    check_true("sentence-initial capital after a cut accepted",
               ok("um so can you fix it", "So can you fix it"))
    check_true("gonna to going to accepted",
               ok("We're gonna need the schema first", "We're going to need the schema first"))
    check_true("name preserved accepted",
               ok("Why does it still say Tavion Brooks has no managers?",
                  "Why does it still say Tavion Brooks has no managers?"))
    check_true("invented name rejected",
               not ok("Open the Covault redesign page",
                      "Open the Covenant redesign page"))
    check_true("invented number rejected",
               not ok("Start the server on port three thousand",
                      "Start the server on port 3000"))
    check_true("spoken number kept accepted",
               ok("Bump it to 16 pixels, um, 16 pixels", "Bump it to 16 pixels"))
    check_true("paraphrase rejected",
               not ok("Check out round one again too.",
                      "Please review the first round once more as well."))
    # Both produced by qwen2.5:3b on this user's own dictations. Every word
    # in each answer was spoken; what gives them away is order and length.
    check_true("reordered and truncated rejected",
               not ok("Is the information on our Marlowe launch deck updated? Like, "
                      "we found, obviously, we found emails and proper contacts on "
                      "Covolt Platform. Are those people updated onto that "
                      "launch deck?",
                      "Are those people updated onto that launch deck? We found "
                      "emails and proper contacts on Covolt Platform."))
    check_true("main clause dropped rejected",
               not ok("I believe we have a better option in that Marlowe redesign "
                      "page, oh sorry, not Marlowe, Covault redesign.",
                      "Actually, not Marlowe, Covault redesign."))
    check_true("correct repair of the same line accepted",
               ok("I believe we have a better option in that Marlowe redesign "
                  "page, oh sorry, not Marlowe, Covault redesign.",
                  "I believe we have a better option in that Covault redesign page."))
    check_true("long filler-heavy dictation accepted",
               ok("Yeah, honestly, maybe the tabs is a good idea, but honestly, "
                  "plays should just be there, because that feed will be changing "
                  "underneath the court, right, as the game progresses.",
                  "Yeah, maybe the tabs is a good idea, but plays should just be "
                  "there because that feed will be changing underneath the court, "
                  "right, as the game progresses."))
    check_true("half-applied correction rejected",
               not ok("Make the header sticky and use the red one, no wait, "
                      "the blue one, and keep the footer",
                      "Make the header sticky and use the blue one, no wait, "
                      "the blue one, and keep the footer"))
    check_true("empty rejected", not ok("Use blue", ""))


def test_normalize():
    """Per-clip level, for the whisper that reached Whisper ten times quieter
    than the voice calibrate measured."""
    print("\nlevel")
    import numpy as np
    quiet = np.zeros(1600, dtype="float32"); quiet[800] = 0.05
    out, f = vfcore.normalize_level(quiet)
    check("quiet clip raised to the target peak", round(float(np.abs(out).max()), 3),
          vfcore.TARGET_PEAK)
    check("factor reported", round(f, 1), 10.0)

    # A live mic with nobody speaking peaks well above SILENT_PEAK; raising
    # it without limit is how "Thank you for watching" comes back.
    hiss = np.zeros(1600, dtype="float32"); hiss[3] = 0.01
    out, f = vfcore.normalize_level(hiss)
    check("boost is capped", f, vfcore.MAX_BOOST)
    check_true("capped clip stays under target",
               float(np.abs(out).max()) < vfcore.TARGET_PEAK)

    faint = np.zeros(1600, dtype="float32"); faint[10] = vfcore.SILENT_PEAK / 2
    out, f = vfcore.normalize_level(faint)
    check("dead input left alone", f, 1.0)
    check_true("dead input not amplified", float(np.abs(out).max()) < vfcore.SILENT_PEAK)

    loud = np.zeros(1600, dtype="float32"); loud[5] = 0.9
    out, f = vfcore.normalize_level(loud)
    check("loud clip left alone", f, 1.0)

    # The raw-audio SILENT_PEAK check must precede any scaling, or a dead
    # microphone would be normalised into noise and the "No mic" diagnosis
    # would never fire.
    import inspect
    fin = inspect.getsource(puck.Engine._finish)
    check_true("silence check happens on raw audio",
               "SILENT_PEAK" in fin and "_leveled" not in fin)
    check_true("preview is levelled the same way",
               "_leveled(" in inspect.getsource(puck.Engine._preview_loop))


def test_card():
    """The live transcript wraps in a card while recording, and the first
    word of a clip is not lost."""
    print("\ncard and first word")
    import inspect

    check_true("the card is wider than any capsule", vfwidget.CARD_W > vfwidget.MAX_W)
    check_true("...without widening the room reserved for capsules",
               vfwidget.CARD_W not in vfwidget.WIDTHS.values())
    place = inspect.getsource(vfwidget.Widget._place)
    check_true("a bottom-anchored card grows upward", 'startswith("bottom")' in place)
    check_true("the card is kept on screen", "_virtual_screen()" in place)
    apply = inspect.getsource(vfwidget.Widget._apply)
    check_true("a stale done/error timer cannot collapse the next state",
               "after_cancel(" in apply)
    check_true("every state change clears the card", "_clear_card()" in apply)
    check_true("a wobbling tap is a click, not a drag",
               "DRAG_SLOP" in inspect.getsource(vfwidget.Widget._drag_move))
    check_true("the card opens at the press, not at the first words",
               '_render_transcript("")' in apply)
    check_true("disarming a cancel brings the card back",
               "_render_transcript(self.transcript)"
               in inspect.getsource(vfwidget.Widget._drag_move))
    # Why the card was slow: the first pass waited 1.5s, passes came every
    # 1.2s, and a word shows one pass after it is heard. The first words now
    # land about 1.4s after the press.
    check_true("the first preview pass does not wait long",
               puck.PARTIAL_MIN_SECONDS <= 0.8)
    check_true("previews come often enough to read along",
               puck.PARTIAL_EVERY <= 0.6)
    check_true("what a preview pass costs is logged",
               "preview:" in inspect.getsource(puck.Engine._preview_loop))
    check_true("nothing waits between release and paste",
               not re.search(r"\b(review|pending)\b", inspect.getsource(puck.Engine)))

    # The first word. Measured on this machine: the microphone takes 224ms
    # to open cold and 7ms warm, and Whisper drops a first word that starts
    # at sample zero.
    src = inspect.getsource(puck.Engine._transcribe)
    check_true("the clip gets a silent lead-in before Whisper hears it",
               "LEAD_IN_SECONDS" in src)
    check_true("a slow microphone open is logged",
               "mic opened in" in inspect.getsource(puck.Engine.start))
    check_true("the lead-in does not count as speech the detector dropped",
               src.index("- LEAD_IN_SECONDS") < src.index("vad kept"))


def test_config():
    print("\nconfig")
    cfg = vfcore.load_config()
    for key in ("hotkey", "gain", "vad_threshold", "tail_ms", "min_silence_ms",
                "widget_anchor", "paste_to_origin"):
        check_true(f"{key} present", key in cfg)
    # save_config drops anything not in DEFAULTS, which silently loses settings.
    check_true("widget_anchor is a known anchor",
               cfg["widget_anchor"] in vfwidget.ANCHORS)


def main():
    for fn in (test_cleanup, test_wer, test_hotkey_parsing, test_hotkey_advice,
               test_capsule, test_widths, test_theme, test_logo_ladder,
               test_mark_in_puck, test_wiring, test_instruct,
               test_no_audio_message, test_shortcut_icon,
               test_live_preview, test_corrections, test_polish,
               test_normalize, test_card, test_config):
        fn()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {', '.join(FAILURES)}\n")
        return 1
    print("all checks passed\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
