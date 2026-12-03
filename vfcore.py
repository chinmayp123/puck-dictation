"""Shared core for Puck: config, CUDA setup, audio helpers, text cleanup, paste."""
import json
import os
import re
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
# Names, one per line, "#" for a comment. The same as "vocabulary" in the
# config, kept as a file because a list of a hundred players pasted out of a
# spreadsheet does not belong in JSON, and because it can be edited while
# Puck runs: it is re-read when it changes. Ignored by git like config.json;
# the people in it are the user's family and clients.
NAMES_PATH = HERE / "names.txt"
LOG_PATH = HERE / "puck.log"
SAMPLE_RATE = 16000

DEFAULTS = {
    "mic": None,                  # None = system default input
    "mic_name": None,             # what that index was called when it was chosen
    "hotkey": "<ctrl>+`",
    "model": "turbo",
    "language": "en",
    "device": "cuda",
    "gain": 1.0,                  # applied to captured audio before transcription
    "noise_floor": 0.0,           # measured ambient RMS
    "speech_level": 0.0,          # measured speaking RMS
    "vad_threshold": 0.5,         # lower = more sensitive, better for quiet voices
    "beam_size": 5,
    "live_preview": True,     # show a rough transcript while still speaking
    "instruct_mode": False,   # Shift+hotkey rewrites the selection; sends it to the
                              # claude CLI, so it is opt-in rather than default
    "repair_corrections": False,  # apply spoken "scratch that" / "sorry, not X, Y"
                                  # corrections; same backend as instruct mode, so
                                  # the same opt-in
    "polish_always": False,   # every dictation through a LOCAL model: fillers
                              # out, corrections applied, nothing else touched.
                              # Needs Ollama; never falls back to the network
    "polish_model": "qwen2.5:3b-instruct",
    "ollama_url": "http://127.0.0.1:11434",   # not localhost: on Windows,
                              # Python resolves that name through IPv6 first
                              # and waits ~2s before trying 127.0.0.1. Ollama
                              # answers in 0.1s; the name cost twenty times that
    "normalize": True,        # bring a quiet clip up to a consistent level
                              # before Whisper hears it - whispering, mostly

    "tail_ms": 250,          # keep capturing after release so the last word survives
    "min_silence_ms": 900,   # pauses shorter than this do not end an utterance

    "cleanup": True,
    "multiline": False,
    "widget": True,
    "widget_always": False,       # keep a dim pill on screen when idle
    "widget_follow": True,     # position the pill relative to the focused window
    "widget_anchor": "top_right",   # top_right | top_center | bottom_right | bottom_center
    "paste_to_origin": True,   # paste where dictation started, not where focus ended up
    "widget_pos": None,           # [x, y] once the user drags it somewhere
    "sounds": True,
    "vocabulary": [],             # names Whisper should know - products,
                                  # clients, people. Appended to the prompt,
                                  # last, because Whisper keeps the end of a
                                  # long prompt and drops the start. More of
                                  # them go in names.txt; see known_names()
    "replacements": {},           # {"Covault": "Kovalt"}: a mishearing that
                                  # keeps coming back, swapped after the fact,
                                  # whole words only. A key with a capital
                                  # matches case-sensitively, so a proper noun
                                  # does not catch the common word
    "initial_prompt": (
        'Dictated instructions from a software developer to a coding assistant, often about the Puck dictation app itself. Likely terms: git, commit, branch, merge, rebase, repo, npm, pnpm, TypeScript, JavaScript, Python, React, Next.js, API, JSON, CLI, async, await, function, variable, endpoint, middleware, database, schema, Docker, refactor, dependency, pull request, Claude Code, Claude in Chrome, Google Chrome, browser, tab, extension, screenshot, Ollama, Gemma, Whisper, transcription, dictation, hotkey, microphone, calibration, tray icon, pill, overlay, widget, clipboard, terminal, and the states idle, recording, transcribing, done, and error.'
    ),
}


def load_config():
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    # Environment variables still win, so one-off overrides keep working.
    env_map = {
        "PUCK_MODEL": ("model", str),
        "PUCK_HOTKEY": ("hotkey", str),
        "PUCK_LANG": ("language", str),
        "PUCK_DEVICE": ("device", str),
        "PUCK_MIC": ("mic", int),
        "PUCK_CLEANUP": ("cleanup", lambda v: v != "0"),
        "PUCK_MULTILINE": ("multiline", lambda v: v == "1"),
        "PUCK_WIDGET": ("widget", lambda v: v != "0"),
    }
    for env, (key, cast) in env_map.items():
        if env in os.environ and os.environ[env] != "":
            try:
                cfg[key] = cast(os.environ[env])
            except Exception:
                pass
    return cfg


def save_config(cfg):
    keep = {k: v for k, v in cfg.items() if k in DEFAULTS}
    CONFIG_PATH.write_text(json.dumps(keep, indent=2), encoding="utf-8")


def log(msg):
    stamp = time.strftime("%H:%M:%S")
    line = f"[{stamp}] {msg}"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass
    try:
        print(line, flush=True)
    except Exception:
        pass


def register_cuda_dlls():
    """Expose the pip-installed CUDA libraries before ctranslate2 loads."""
    import site
    roots = []
    local = HERE / ".venv" / "Lib" / "site-packages" / "nvidia"
    if local.exists():
        roots.append(local)
    for sp in site.getsitepackages() + [site.getusersitepackages()]:
        cand = Path(sp) / "nvidia"
        if cand.exists() and cand not in roots:
            roots.append(cand)
    for root in roots:
        for dll_dir in root.glob("*/bin"):
            try:
                os.add_dll_directory(str(dll_dir))
            except (OSError, AttributeError):
                pass
            os.environ["PATH"] = str(dll_dir) + os.pathsep + os.environ.get("PATH", "")


# ------------------------------------------------------------------- audio
def device_name(index):
    """The name of an input device index, or None."""
    if index is None:
        return None
    try:
        import sounddevice as sd
        return sd.query_devices()[int(index)]["name"]
    except Exception:
        return None


def resolve_mic(cfg):
    """The device index to record from, or None for the system default.

    A stored index is not a stable handle. Unplug a headset or let a phone
    drop off Continuity and every device after it renumbers, so the index
    that was a microphone yesterday can be an HDMI capture card today - and
    nothing notices, it just records silence.

    The name is therefore authoritative and the index only a hint: if they
    still agree, use the index; if the name turns up elsewhere, follow it and
    say so; if neither resolves, fall back to the system default rather than
    record from whatever now sits at that number.
    """
    index, name = cfg.get("mic"), cfg.get("mic_name")
    if index is None and not name:
        return None
    try:
        import sounddevice as sd
        devices = sd.query_devices()
    except Exception:
        return index

    def is_input(i):
        return (i is not None and 0 <= i < len(devices)
                and devices[i]["max_input_channels"] > 0)

    if name:
        if is_input(index) and devices[index]["name"] == name:
            return index
        for i, d in enumerate(devices):
            if d["max_input_channels"] > 0 and d["name"] == name:
                log(f"mic '{name}' moved from index {index} to {i}")
                return i
        log(f"mic '{name}' is not connected; using the system default")
        return None

    if is_input(index):
        return index
    log(f"mic index {index} is not an input device now; using the system default")
    return None


# A device that opens cleanly and hands back digital silence is not the same
# as a quiet room. A live microphone idling in silence still carries an
# electrical noise floor two orders of magnitude above this; an unplugged jack
# or a muted virtual device reads 0.00006, which is what a dead input looks
# like.
SILENT_PEAK = 0.002


def rms(block):
    import numpy as np
    if len(block) == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(block, dtype="float64"))))


def apply_gain(audio, gain):
    import numpy as np
    if gain == 1.0:
        return audio
    return np.clip(audio * gain, -1.0, 1.0).astype("float32")


# Where a clip's loudest sample is put. Whisper is tolerant of level, but a
# whisper arrives ten times quieter than the voice calibrate measured, and
# one fixed gain cannot serve both. Half scale leaves headroom; the cap stops
# a live microphone with nobody talking into it from being raised into the
# hiss where "Thank you for watching" comes from.
TARGET_PEAK = 0.5
MAX_BOOST = 12.0


def normalize_level(audio, target=TARGET_PEAK, max_boost=MAX_BOOST):
    """Scale a clip so its peak sits at `target`. Returns (audio, factor).

    Only ever raises a clip: a loud one is already fine, and lowering it would
    undo the gain calibrate chose. A clip under SILENT_PEAK is left alone -
    the engine has already decided that is a dead input, and amplifying it
    would turn that diagnosis into a hallucinated transcript.
    """
    import numpy as np
    if len(audio) == 0:
        return audio, 1.0
    peak = float(np.abs(audio).max())
    if peak < SILENT_PEAK or peak >= target:
        return audio, 1.0
    factor = min(max_boost, target / peak)
    return (audio * factor).astype("float32"), factor


# -------------------------------------------------------------------- text
_HALLUCINATIONS = {
    "you", "thank you.", "thanks for watching!", "thank you for watching!",
    "bye.", "bye-bye.", ".", "...", "please subscribe!",
    "subtitles by the amara.org community", "transcription by castingwords",
    "so", "okay.", "[blank_audio]", "[silence]", "thank you",
}

_FILLER = re.compile(r"\b(?:um+|uh+|erm|ah+|mm+|hmm+)\b[,.]?\s*", re.IGNORECASE)
_REPEAT_PHRASE = re.compile(r"\b(\w+(?:\s+\w+)?)(?:\s+\1\b)+", re.IGNORECASE)
_SPACE_BEFORE_PUNCT = re.compile(r"\s+([,.!?;:])")
_MULTISPACE = re.compile(r"[ \t]{2,}")


# Genuine hyphenated prefixes, so "re-run" and "pre-commit" are never collapsed.
_REAL_PREFIXES = {"re", "pre", "co", "de", "un", "non", "ex", "bi", "sub", "mid", "anti"}
_FRAGMENT = re.compile(r"\b((?:[A-Za-z]{1,3}-){1,4})([A-Za-z]{2,})\b")


def _strip_stutters(text):
    """Collapse repeated onsets Whisper writes as hyphens: "th-th-that" -> "that".

    Only collapses when every fragment is a prefix of the word that follows, so
    real hyphenation ("re-run", "e-mail", "x-ray", "up-to-date") survives.
    """
    def repl(m):
        frags = [f for f in m.group(1).split("-") if f]
        word = m.group(2)
        if any(f.lower() in _REAL_PREFIXES for f in frags):
            return m.group(0)
        if all(word.lower().startswith(f.lower()) for f in frags):
            return word
        return m.group(0)

    return _FRAGMENT.sub(repl, text)


def clean(text, enabled=True, replacements=None):
    t = text.strip()
    if enabled:
        if t.lower() in _HALLUCINATIONS:
            return ""
        t = _FILLER.sub("", t)
        t = _strip_stutters(t)
        t = _REPEAT_PHRASE.sub(r"\1", t)
        t = _SPACE_BEFORE_PUNCT.sub(r"\1", t)
        t = _MULTISPACE.sub(" ", t).strip()
        t = re.sub(r"^[,.;:!?\s]+", "", t)
        if t and t[0].islower():
            t = t[0].upper() + t[1:]
    return replace_words(t, replacements)


def replace_words(text, replacements):
    """Swap the mishearings the user has told us about, whole words only.

    Cleanup never renames a word on its own; this is the user doing it. A
    key with a capital letter matches case-sensitively: "Cobalt" is what
    Whisper makes of a muffled "Kovalt" mid-sentence, capitalised as a
    name, and that must not catch "the cobalt list".
    """
    for wrong, right in (replacements or {}).items():
        if not wrong or not right:
            continue
        flags = 0 if any(c.isupper() for c in wrong) else re.IGNORECASE
        text = re.sub(r"(?<!\w)" + re.escape(wrong) + r"(?!\w)", right, text,
                      flags=flags)
    return text


_names_file = {"stamp": None, "names": []}


def file_names():
    """The names in names.txt, in the order written. Re-read when the file
    changes, so a name added mid-session counts on the next dictation; the
    stat() this costs per call is nothing next to a transcription."""
    try:
        stamp = NAMES_PATH.stat().st_mtime_ns
    except OSError:
        return []
    if stamp != _names_file["stamp"]:
        names = []
        try:
            # utf-8-sig: Notepad and Excel save a byte-order mark, which
            # would otherwise ride along on the first name.
            for line in NAMES_PATH.read_text(encoding="utf-8-sig").splitlines():
                line = line.split("#", 1)[0].strip()
                if line:
                    names.append(line)
        except OSError:
            pass
        _names_file.update(stamp=stamp, names=names)
    return list(_names_file["names"])


def known_names(cfg):
    """Every name the user has taught Puck: the config's vocabulary first,
    then names.txt, each once, in the order given.

    The order is the one thing the user controls about which names Whisper
    hears about, because its prompt takes about ten after the base prompt
    (prompt_names); the polish model takes the whole list.
    """
    out, seen = [], set()
    for n in list(cfg.get("vocabulary") or []) + file_names():
        n = (n or "").strip()
        if n and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


# Whisper keeps the last 223 tokens of its prompt; the rest of its 448-token
# context is for the words it will write. The estimates below run high on
# purpose - names tokenise badly, "Antetokounmpo" is six tokens - and the
# budget stops short of the limit, so that what is dropped is dropped here,
# from the end of the list, and not by Whisper from the front of it.
PROMPT_TOKENS = 215
_NAMES_LEAD = 6          # "Names that come up: " and the final "."


def prompt_names(names, base=""):
    """The head of `names` that fits in Whisper's prompt after `base`."""
    budget = PROMPT_TOKENS - len(base) / 4 - _NAMES_LEAD
    kept, used = [], 0.0
    for n in names:
        cost = len(n) / 3 + 1
        if used + cost > budget:
            break
        kept.append(n)
        used += cost
    return kept


def whisper_prompt(cfg, names=None):
    """The text Whisper is primed with, or None.

    Names go last. Whisper keeps only the final stretch of a long prompt,
    and the names are the part that cannot be recovered from the audio: a
    muffled "Kovalt" with no prompt came out "Covault". As many as fit
    after the base prompt, first in the list first; see prompt_names.
    """
    base = (cfg.get("initial_prompt") or "").strip()
    names = prompt_names(known_names(cfg) if names is None else names, base)
    if names:
        base = (base + " " if base else "") + "Names that come up: " + ", ".join(names) + "."
    return base or None


# Phrases a speaker uses to take something back mid-dictation. Each one here
# was said into Puck and pasted verbatim - "oh sorry, not Marlowe, Covault" -
# because cleanup can delete filler but has no idea what was being cancelled.
#
# This is only the gate. Deciding what the correction replaces needs a language
# model, so a match hands the text to vfinstruct.repair() rather than to a
# regex; the vocabulary is deliberately narrow because a false positive costs
# a round-trip to that model on a dictation that needed none. "I mean", a bare
# "wait", "cancel it" and "ignore it" are left out for that reason: in prompts
# to a coding assistant they are instructions, not retractions, and each was
# found in the log doing exactly that.
_CORRECTION = re.compile(
    r"\b(?:"
    r"(?:scratch|scrap|strike) (?:that|this)"
    r"|forget (?:that|what I (?:just )?said)"
    r"|never ?mind"
    r"|no,? wait|wait,? no|actually,? no"
    r"|(?:oh,? )?sorry,? (?:not|no|I mean|I meant)"
    r"|I meant(?: to say)?"
    r"|let me (?:rephrase|start (?:over|again)|say that again|try (?:that )?again)"
    r"|start over|or rather|correction[,:]"
    r")\b",
    re.IGNORECASE)


def has_correction(text):
    """Does this dictation contain a spoken self-correction?"""
    return bool(_CORRECTION.search(text or ""))


# Case and edge punctuation churn between consecutive decodes for reasons a
# reader does not care about - one pass says "hello", the next "Hello," - and
# treating that as disagreement would stall the settled prefix on the first
# word forever.
_LOOSE_EDGES = re.compile(r"^\W+|\W+$")


def agreed_words(previous, current):
    """How many leading words two consecutive transcriptions agree on.

    A live preview re-decodes the whole clip every pass, so the tail of one
    pass is routinely replaced by the next: Whisper is guessing an ending for
    audio that stops mid-sentence. Words that survive two independent decodes
    are the ones that were really said, and are safe to show to someone who is
    reading while they speak.
    """
    n = 0
    for a, b in zip(previous.split(), current.split()):
        if _LOOSE_EDGES.sub("", a).lower() != _LOOSE_EDGES.sub("", b).lower():
            break
        n += 1
    return n


def settle_preview(previous, current, settled):
    """What a live preview should show, given the last pass and what is up.

    `previous` and `current` are consecutive decodes of the same growing clip,
    `settled` is the text already on screen. Returns the text to show, which is
    `settled` itself when nothing new has been confirmed.

    The result never shrinks and never revises a word it has already shown. A
    later pass genuinely can change its mind about earlier audio, and honouring
    that is what made the preview unreadable - the text rewrote itself under
    someone who was reading it while speaking. Going slightly stale costs
    nothing here: the final transcription is a separate full-quality pass, and
    it, not this, is what gets pasted.
    """
    words = current.split()[:agreed_words(previous, current)]
    return " ".join(words) if len(words) > len(settled.split()) else settled


def normalize_for_scoring(text):
    t = text.lower()
    t = re.sub(r"[^a-z0-9\s]", " ", t)
    return t.split()


def word_error_rate(reference, hypothesis):
    """Standard WER via Levenshtein distance over words. 0.0 is perfect."""
    ref = normalize_for_scoring(reference)
    hyp = normalize_for_scoring(hypothesis)
    if not ref:
        return 1.0
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[len(hyp)] / len(ref)


# ------------------------------------------------------------------ windows
# Everything below is platform work, and vfplatform owns it. `target` is an
# opaque token minted by vfplatform.foreground_window() - an HWND on Windows,
# a pid plus an accessibility handle on macOS. Nothing here looks inside it.
def foreground_window():
    """(token, title) of the focused window, for remembering where to paste."""
    import vfplatform
    return vfplatform.foreground_window()


def focus_window(target):
    """Bring the remembered window back to the foreground."""
    import vfplatform
    return vfplatform.focus_window(target)


def _release_stuck_modifiers():
    """Release only modifiers that are physically down.

    Sending a keyup for a modifier that was never pressed is not harmless: on
    Windows a lone Alt keyup is how the menu bar activates, which made
    terminals flicker on every paste.

    Nothing to do on macOS - and it must do nothing. The chord is posted as a
    CGEvent carrying its own flags, so no stray physical modifier can leak
    into it, and merely CONSTRUCTING pynput's Controller here would kill the
    process: its __init__ builds a keycode map through
    TSMGetInputSourceProperty, which HIToolbox asserts must run on the main
    thread, while every caller below runs on the transcription thread.
    """
    import vfplatform
    if vfplatform.IS_MAC:
        return
    for mod in vfplatform.held_modifiers():
        try:
            kb.release(mod)
        except Exception:
            pass
    time.sleep(0.02)


def read_selection(target=None):
    """Copy the focused window's selection, leaving the clipboard as it was.

    Returns the selected text, or "" if nothing was selected. Copy on an empty
    selection is a no-op in most apps, which is why the previous clipboard
    contents are cleared first - otherwise stale clipboard text would be
    mistaken for a selection.
    """
    import pyperclip
    import vfplatform
    if target and not focus_window(target):
        return ""
    try:
        previous = pyperclip.paste()
    except Exception:
        previous = None
    sentinel = "puck-selection-sentinel"
    try:
        pyperclip.copy(sentinel)
    except Exception:
        return ""
    _release_stuck_modifiers()
    vfplatform.tap_with_cmd("c")
    time.sleep(0.18)
    try:
        got = pyperclip.paste()
    except Exception:
        got = ""
    if previous is not None:
        try:
            pyperclip.copy(previous)
        except Exception:
            pass
    return "" if got == sentinel else got


def send_undo(target=None):
    """Send the undo chord to the window a paste landed in.

    Undo is at the mercy of the target application - some do not implement it,
    and some undo more than the paste. The pasted text is deliberately left on
    the clipboard by the caller so a failed undo is recoverable by hand.
    """
    import vfplatform
    if target and not focus_window(target):
        log("undo: could not focus the original window")
        return False
    _release_stuck_modifiers()
    vfplatform.tap_with_cmd("z")
    return True


# ------------------------------------------------------------------- paste
def paste(text, target=None):
    """Clipboard + paste chord into the focused window, then restore it.

    If `target` is given, focus is returned to that window first. Dictation
    belongs to whichever window was active when recording started - clicking
    elsewhere mid-sentence used to deliver the text to the wrong application.
    """
    import pyperclip
    import vfplatform

    if target and not vfplatform.is_foreground(target):
        if focus_window(target):
            log("focus had moved; returned it to the window you started in")
        else:
            log("WARNING: could not return focus to the original window; "
                "text is on the clipboard")
            return False
    try:
        previous = pyperclip.paste()
    except Exception:
        previous = None
    pyperclip.copy(text)
    time.sleep(0.05)
    _release_stuck_modifiers()
    vfplatform.tap_with_cmd("v")
    if previous is not None:
        # Give the target app time to actually read the clipboard, then hand
        # it back - on a thread. Waiting here used to keep the caller blocked
        # for 600ms after the text had already landed, and since the puck only
        # says "done" once this returns, that time was spent watching it say
        # "Transcribing" about work that was finished.
        def _restore():
            time.sleep(0.6)
            try:
                pyperclip.copy(previous)
            except Exception:
                pass
        import threading
        threading.Thread(target=_restore, daemon=True).start()
    return True
