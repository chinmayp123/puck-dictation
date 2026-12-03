#!/usr/bin/env python
"""
Puck - local, free dictation for Windows.

Tap the hotkey to start recording, tap again to stop. Audio is transcribed
locally with faster-whisper on the GPU, lightly cleaned, and pasted into
whatever window has focus. Nothing leaves the machine.

Settings live in config.json (see calibrate.py to generate them).
"""
import collections
import faulthandler
import os
import signal
import subprocess
import sys
import time
import queue
import threading

# pythonw.exe hands the process no standard streams at all - sys.stdout and
# sys.stderr are both None - so the first write to one raises. Under pythonw
# that write is faulthandler.enable() immediately below, which dies with
# "sys.stderr is None" before a single line can reach the log: the process
# vanishes with no error anywhere.
#
# puckctl redirects to puck.out/puck.err, which is why starting from a terminal
# has always worked and hid this. A .lnk cannot redirect, so both shortcuts
# that launch pythonw directly - the Start Menu entry and "Start Puck at login"
# - died silently every time. Give the process its own streams rather than
# requiring every launcher to supply them.
if sys.stdout is None or sys.stderr is None:
    # Split them the way puckctl's redirect does. vfcore.log() prints every
    # line it writes, so pointing both at puck.err fills the error file with a
    # healthy run - and puckctl tells the user that file is where the reason
    # for a failed start will be.
    def _stream(name):
        return open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 name), "a", encoding="utf-8", buffering=1)

    if sys.stdout is None:
        sys.stdout = _stream("puck.out")
    if sys.stderr is None:
        sys.stderr = _stream("puck.err")

# macOS kills the process outright for some mistakes rather than raising:
# calling a main-thread-only HIToolbox API from a worker traps with SIGTRAP
# and leaves no Python traceback, which reads as "it just vanished". Dump the
# stacks of every thread first so the offending line is in the log.
faulthandler.enable()
for _sig in ("SIGTRAP", "SIGABRT", "SIGILL"):
    try:
        faulthandler.register(getattr(signal, _sig), all_threads=True, chain=True)
    except (AttributeError, ValueError, OSError, RuntimeError):
        pass

import vfcore
import vfinstruct
import vfplatform
import vfwhisper

vfcore.register_cuda_dlls()

import numpy as np
import sounddevice as sd
from pynput import keyboard

SAMPLE_RATE = vfcore.SAMPLE_RATE
MIN_SECONDS = 0.35
# Held longer than this and the release stops recording (push-to-talk).
# Shorter is treated as a tap, which toggles until the next tap.
HOLD_SECONDS = 0.45
# Below this, the vocabulary prompt outweighs the audio and Whisper starts
# inventing words (a lone "were" became "Word"), so short clips go unprompted.
PROMPT_MIN_SECONDS = 1.5
# Live preview: re-transcribe what has been said so far, cheaply.
# The card fills in at this cadence, and words show one pass after they are
# first heard (two passes must agree). 0.6s puts the first words up about
# 1.4s after the press; a greedy pass over a few seconds of audio costs a
# fraction of that on CUDA, and the loop backs off by itself where it does
# not. The log line "preview: N pass(es), 0.12s each" is the check.
PARTIAL_EVERY = 0.6
# Silence put in front of every clip before Whisper hears it. Without a
# lead-in Whisper tends to drop the first word, and the voice detector needs
# a few frames to decide that speech has begun - "Push these changes" came
# back as "Changes." from a 1.9s clip of which the detector kept 1.2s.
LEAD_IN_SECONDS = 0.5
PARTIAL_MIN_SECONDS = 0.8  # the first pass waits for this much audio


_SOUNDS = True


def beep(kind):
    if not _SOUNDS:
        return
    vfplatform.beep(kind)


class Engine:
    def __init__(self, cfg, widget=None):
        self.cfg = cfg
        self.widget = widget
        self.chunks = []
        self.chunks_lock = threading.Lock()
        self.model_lock = threading.Lock()
        self.partial = ""          # the settled preview, shown on the puck
        self._preview_last = ""    # the previous pass, to agree against
        self.stream = None
        self.recording = False
        self.busy = False
        self.ready = False
        self.model = None
        self.tray = None
        self.armed = False
        self.stopping = False
        self.press_time = 0.0
        self.target = None
        self.target_title = ""
        self.recent = collections.deque(maxlen=5)
        self.last_paste = None          # (text, hwnd) for undo
        self.discard = False
        self.instruct = False
        self.selection = ""
        self.lock = threading.Lock()

    # -- model -------------------------------------------------------------
    def load_model(self):
        model = vfwhisper.load(self.cfg)
        if model is None:
            beep("error")
            if self.widget:
                self.widget.post("error", text="No engine")
            return
        self.model = model
        self.ready = True
        beep("ready")
        if self.widget:
            self.widget.post("done", text="Puck ready")

    # -- recording ---------------------------------------------------------
    def _callback(self, indata, frames_count, time_info, status):
        if not self.recording:
            return
        with self.chunks_lock:
            self.chunks.append(indata.copy())
        if self.widget:
            level = vfcore.rms(indata[:, 0]) * self.cfg["gain"]
            self.widget.post("level", value=level)

    def start(self):
        with self.chunks_lock:
            self.chunks = []
        self.partial = ""
        self._preview_last = ""
        t_open = time.time()
        kwargs = dict(samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                      callback=self._callback, blocksize=1024)
        mic = vfcore.resolve_mic(self.cfg)
        if mic is not None:
            kwargs["device"] = int(mic)
        if self.cfg.get("paste_to_origin", True):
            self.target, self.target_title = vfcore.foreground_window()
        self.selection = ""
        if self.instruct:
            self.selection = vfcore.read_selection(self.target)
            if not self.selection:
                vfcore.log("instruct: nothing selected, dictating instead")
                self.instruct = False
            else:
                vfcore.log(f"instruct: {len(self.selection)} chars selected")
        self.stream = sd.InputStream(**kwargs)
        self.stream.start()
        self.recording = True
        opened_ms = (time.time() - t_open) * 1000
        beep("start")
        self._mic_label = (vfcore.device_name(mic) or "system default").strip()
        vfcore.log(f"recording from {self._mic_label!r} "
                   f"(target: {self.target_title[:48]!r})")
        if opened_ms > 100:
            # Measured 224ms cold, 7ms warm. The chime plays once the device
            # is open; a word said before it was never heard, and this line
            # is how to tell that from a word the model dropped.
            vfcore.log(f"mic opened in {opened_ms:.0f}ms - nothing said "
                       f"before the chime was heard")
        if self.widget:
            self.widget.post("recording")
            self.widget.post("target", name=_window_label(self.target_title))
        if self.tray:
            self.tray.set_state("recording")
        if self.cfg.get("live_preview", True):
            threading.Thread(target=self._preview_loop, daemon=True).start()

    def _snapshot(self):
        with self.chunks_lock:
            if not self.chunks:
                return None
            return np.concatenate(self.chunks, axis=0).flatten()

    def _preview_loop(self):
        """Re-transcribe the audio so far while the user is still talking.

        Cheap where cheapness is free - greedy decoding, no VAD - because this
        is a glanceable preview, not the result. It shares the engine's single
        model rather than loading a second copy, and skips its turn entirely if
        the real transcription is using it.

        What it shows is not what the model just said. Each pass re-decodes the
        whole clip from scratch, and the clip stops mid-sentence, so Whisper
        guesses an ending that the next pass then replaces. Reading that while
        speaking is the complaint this loop exists to serve: the text rewrote
        itself under the reader. Only words two consecutive passes agree on are
        posted, and the settled text never shrinks.
        """
        interval = PARTIAL_EVERY
        passes = spent = 0
        while self.recording:
            time.sleep(interval)
            # Once the user has let go, the only thing that matters is the real
            # transcription; a preview started now just makes them wait for it.
            if not self.recording or not self.ready or self.stopping:
                break
            audio = self._snapshot()
            if audio is None or len(audio) / SAMPLE_RATE < PARTIAL_MIN_SECONDS:
                continue
            if not self.model_lock.acquire(blocking=False):
                continue
            # The vocabulary prompt is the difference between "rebase" and "re
            # base" in something the user is reading, so the preview gets it
            # too. Guarded on duration exactly as the final pass is: on a short
            # clip Whisper starts transcribing the prompt itself.
            prompt = vfcore.whisper_prompt(self.cfg)
            if len(audio) / SAMPLE_RATE < PROMPT_MIN_SECONDS:
                prompt = None
            started = time.time()
            try:
                text = self.model.transcribe(
                    self._leveled(audio)[0],
                    language=None if self.cfg["language"] == "auto" else self.cfg["language"],
                    beam_size=1, vad=None,
                    initial_prompt=prompt,
                    condition_on_previous_text=False)
            except Exception:
                text = ""
            finally:
                self.model_lock.release()
            passes += 1
            spent += time.time() - started
            # This loop assumed a preview is far cheaper than the real pass -
            # true on CUDA, where greedy decoding is a fraction of beam search.
            # On MLX there is no beam decoder, so a preview costs the same
            # ~1.5s as the final transcription and, at a fixed short interval,
            # they queue back-to-back holding the lock the final pass needs.
            # Back off to what a preview actually costs here.
            interval = max(PARTIAL_EVERY, (time.time() - started) * 1.5)

            # Cleaned, so the preview reads like the text that will actually be
            # pasted rather than raw model output with the fillers still in.
            # Pure string work: it costs nothing on this thread.
            text = vfcore.clean(text, self.cfg["cleanup"], self.cfg.get("replacements"))
            # Only what two passes agree on, and never less than is already up.
            # See vfcore.settle_preview for why it may not revise itself.
            shown = vfcore.settle_preview(self._preview_last, text, self.partial)
            self._preview_last = text
            if self.recording and shown != self.partial:
                self.partial = shown
                if self.widget:
                    self.widget.post("partial", text=shown)
        if passes:
            # What a pass costs here, so a slow card can be blamed on the
            # right thing: the schedule above, or the machine.
            vfcore.log(f"preview: {passes} pass(es), {spent / passes:.2f}s each")

    def stop(self):
        """Keep capturing briefly, then finalise off-thread.

        Releasing the key used to close the mic immediately, clipping the last
        word. The tail keeps recording for a moment; it runs on its own thread
        so the keyboard listener is never blocked.
        """
        if self.stopping:
            return
        self.stopping = True
        # Say so now, not in 350ms. From the user's side talking is over the
        # moment they let go; the tail and the device teardown that follow are
        # ours, and leaving "Listening" up through them reads as a stall.
        if self.widget and not self.discard:
            self.widget.post("transcribing")
        threading.Thread(target=self._finish, daemon=True).start()

    def cancel(self):
        """Discard the recording in flight - the user slid the puck away."""
        with self.lock:
            if not self.recording:
                return
            self.discard = True
        vfcore.log("recording discarded")
        self.stop()

    def _finish(self):
        tail = self.cfg.get("tail_ms", 250) / 1000.0
        if tail > 0:
            time.sleep(tail)
        self.recording = False
        # Clearing `recording` is what stops the callback appending, so the
        # chunks are safe to take now - before closing the device, which costs
        # ~100ms of PortAudio teardown that nothing downstream waits on.
        with self.chunks_lock:
            chunks = list(self.chunks)
            self.chunks = []
        stream, self.stream = self.stream, None
        if stream is not None:
            def _close():
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
            threading.Thread(target=_close, daemon=True).start()
        beep("stop")
        if self.discard:
            self.discard = False
            self.instruct = False
            self.selection = ""
            self.stopping = False
            if self.widget:
                self.widget.post("error", text="Discarded")
            if self.tray:
                self.tray.flash("idle", 0.1)
            return
        if not chunks:
            if self.widget:
                self.widget.post("error", text="Nothing captured")
            self.stopping = False
            return
        audio = np.concatenate(chunks, axis=0).flatten()
        seconds = len(audio) / SAMPLE_RATE

        # A device that yields nothing at all is not the same as someone who
        # said nothing, and "no speech" reads as the second. This happens for
        # real: a Bluetooth headset in A2DP has no microphone to offer, and a
        # multi-host headset routes its boom mic to whichever link owns it -
        # so the device is listed, opens cleanly, and returns pure silence.
        peak = float(np.abs(audio).max()) if len(audio) else 0.0
        if peak < vfcore.SILENT_PEAK:
            mic = getattr(self, "_mic_label", "the microphone")
            vfcore.log(f"NO AUDIO from {mic!r} (peak {peak:.5f}) - it is "
                       f"unplugged, muted, in use elsewhere, or offers no "
                       f"input on this connection")
            beep("error")
            if self.widget:
                self.widget.post("error", text=no_audio_label(mic))
            if self.tray:
                self.tray.flash("error")
            self.stopping = False
            return
        if seconds < MIN_SECONDS:
            vfcore.log("too short, ignored")
            if self.widget:
                self.widget.post("error", text="Too short")
            self.stopping = False
            return
        if self.widget:
            self.widget.post("transcribing")
        if self.tray:
            self.tray.set_state("transcribing")
        self.stopping = False
        threading.Thread(target=self._transcribe, args=(audio, seconds),
                         daemon=True).start()

    def _leveled(self, audio):
        """The clip as Whisper should hear it: calibrated gain, then raised to
        a consistent peak if it came in quiet. Returns (audio, boost)."""
        audio = vfcore.apply_gain(audio, self.cfg["gain"])
        if not self.cfg.get("normalize", True):
            return audio, 1.0
        return vfcore.normalize_level(audio)

    def _transcribe(self, audio, seconds):
        self.busy = True
        t0 = time.time()
        prompt = vfcore.whisper_prompt(self.cfg)
        if seconds < PROMPT_MIN_SECONDS:
            prompt = None
        self.model_lock.acquire()
        try:
            audio, boost = self._leveled(audio)
            audio = np.concatenate([
                np.zeros(int(LEAD_IN_SECONDS * SAMPLE_RATE), dtype=audio.dtype),
                audio])
            raw = self.model.transcribe(
                audio,
                language=None if self.cfg["language"] == "auto" else self.cfg["language"],
                beam_size=self.cfg["beam_size"],
                vad=dict(threshold=self.cfg["vad_threshold"],
                         min_silence_duration_ms=self.cfg["min_silence_ms"]),
                initial_prompt=prompt,
                condition_on_previous_text=False,
            )
        except Exception as exc:
            vfcore.log(f"transcription failed: {exc}")
            beep("error")
            if self.widget:
                self.widget.post("error", text="Failed")
            self.busy = False
            return
        finally:
            self.model_lock.release()

        text = vfcore.clean(raw, self.cfg["cleanup"], self.cfg.get("replacements"))
        if not self.cfg["multiline"]:
            text = " ".join(text.split())
        elapsed = time.time() - t0

        # Two quiet-voice diagnostics, only when there is something to say.
        if boost > 1.5:
            vfcore.log(f"level: raised {boost:.1f}x")
        vad = getattr(self.model, "last_vad", None)
        if vad and vad[0] > 0:
            # The lead-in is silence by construction, so the detector drops
            # it every time; it must not read as speech thrown away.
            heard = max(0.0, vad[0] - LEAD_IN_SECONDS)
            if heard > 0 and vad[1] < 0.7 * heard:
                vfcore.log(f"vad kept {vad[1]:.1f}s of {heard:.1f}s")

        # The model pass. Two tiers:
        #  - polish_always: every dictation through the local model, fillers
        #    and retractions out. Local only - when Ollama is not answering
        #    this tier is skipped, never replaced by a network round-trip on
        #    every sentence.
        #  - repair_corrections: a dictation that contains a spoken
        #    retraction, through the claude CLI. The regex decides whether
        #    to ask; what "no wait" cancels is the model's call.
        # The second runs when the first did not change a dictation that has
        # a retraction in it - the 3B model declines more often than it
        # errs, and the lines it declined on in testing were the ones Sonnet
        # had repaired correctly. Four seconds on those, nothing on the rest.
        # Neither touches a clip too short for the vocabulary prompt - on one
        # word a model has nothing to fix and room to invent - nor speech that
        # is itself an instruction, which goes to a model regardless.
        spoken = how = None
        if text and not self.instruct and seconds >= PROMPT_MIN_SECONDS:
            fixed = None
            t1 = time.time()
            if self.cfg.get("polish_always") and vfinstruct.local_available(self.cfg):
                how = "polished"
                fixed = vfinstruct.polish(text, self.cfg)
                if not fixed or fixed == text:
                    vfcore.log(f"polish: unchanged after {time.time() - t1:.1f}s")
                    how = None
            if (not how and self.cfg.get("repair_corrections")
                    and vfcore.has_correction(text) and vfinstruct.available()):
                how = "repaired"
                t1 = time.time()
                if self.widget:
                    self.widget.post("instructing", text="Repairing")
                fixed = vfinstruct.repair(text)
            if how:
                if fixed and fixed != text:
                    spoken, text = text, fixed
                    vfcore.log(f"{how[:-2]}: {time.time() - t1:.1f}s")
                else:
                    vfcore.log(f"{how[:-2]}: unchanged after {time.time() - t1:.1f}s")
                    how = None

        if not text:
            vfcore.log(f"no speech detected ({elapsed:.1f}s)")
            beep("error")
            if self.widget:
                self.widget.post("error", text="No speech")
            if self.tray:
                self.tray.flash("error")
            self.busy = False
            return
        if self.instruct:
            self._apply_instruction(text)
            return
        self._deliver(text, spoken, how, raw, seconds, elapsed)

    def _deliver(self, text, spoken, how, raw, seconds, elapsed):
        """Paste the finished text and account for it - the one place that
        does, so undo, Paste recent and the log all see what landed."""
        delivered = vfcore.paste(text, self.target)
        if not delivered:
            beep("error")
            vfcore.log(f"NOT PASTED (target window gone): {text}")
            if self.widget:
                self.widget.post("error", text="On clipboard")
            if self.tray:
                self.tray.flash("error")
            self.busy = False
            return
        beep("done")
        self.recent.appendleft(text)
        self.last_paste = (text, self.target)
        vfcore.log(f"{seconds:.1f}s -> {elapsed:.1f}s ({seconds / elapsed:.1f}x): {text}")
        if spoken:
            # The model pass is the one step that can change meaning, so
            # the text it replaced is always in the log beside it.
            vfcore.log(f"    {how} from: {spoken}")
        if raw.strip() != (spoken or text):
            # So it is always auditable how much the cleanup rewrote.
            vfcore.log(f"    raw was: {raw.strip()}")
        if self.widget:
            self.widget.post("done", text=text)
        if self.tray:
            self.tray.flash("done")
        self.busy = False

    # -- hotkey ------------------------------------------------------------
    def _apply_instruction(self, instruction):
        """Rewrite the captured selection according to what was said."""
        selection, self.selection = self.selection, ""
        self.instruct = False
        if self.widget:
            self.widget.post("instructing")
        if self.tray:
            self.tray.set_state("transcribing")
        vfcore.log(f"instruct: \"{instruction[:60]}\" over {len(selection)} chars")
        result = vfinstruct.rewrite(instruction, selection)
        if not result:
            beep("error")
            if self.widget:
                self.widget.post("error", text="Rewrite failed")
            if self.tray:
                self.tray.flash("error")
            self.busy = False
            return
        vfcore.paste(result, self.target)
        self.last_paste = (result, self.target)
        self.recent.appendleft(result)
        beep("done")
        vfcore.log(f"instruct: replaced with {len(result)} chars")
        if self.widget:
            self.widget.post("done", text=result)
        if self.tray:
            self.tray.flash("done")
        self.busy = False

    def undo_last(self):
        """Undo the paste the puck is currently reporting."""
        if not self.last_paste:
            return
        text, target = self.last_paste
        self.last_paste = None
        ok = vfcore.send_undo(target)
        vfcore.log(f"undo {'sent' if ok else 'failed'} for: {text[:40]}")
        if self.widget:
            self.widget.post("error", text="Undone" if ok else "Undo failed")

    def paste_recent(self, text):
        """Re-paste an earlier dictation into whatever has focus now."""
        vfcore.paste(text)
        vfcore.log(f"re-pasted: {text[:40]}")
        if self.widget:
            self.widget.post("done", text=text)

    def on_hotkey_press(self):
        """Tap to toggle, or hold to talk - decided on release."""
        with self.lock:
            if not self.ready:
                vfcore.log("hotkey pressed but model still loading")
                return
            if self.stopping:
                vfcore.log("finishing previous recording, ignoring")
                return
            if self.busy and not self.recording:
                vfcore.log("still transcribing, ignoring")
                return
            if self.recording:
                self.stop()                     # second tap of a toggle
                self.armed = False
            else:
                self.instruct = (self.cfg.get("instruct_mode", False)
                                 and vfplatform.modifier_down("shift"))
                self.start()
                self.press_time = time.time()
                self.armed = True

    def on_hotkey_release(self):
        with self.lock:
            if self.recording and self.armed:
                held_for = time.time() - self.press_time
                if held_for >= HOLD_SECONDS:
                    vfcore.log(f"released after {held_for:.1f}s - push-to-talk stop")
                    self.stop()
            self.armed = False


# Punctuation keys report char=None while a modifier is held, so they have to
# be identified by virtual-key code instead.
OEM_VK = {
    192: "`", 189: "-", 187: "=", 219: "[", 221: "]", 220: "\\",
    186: ";", 222: "'", 188: ",", 190: ".", 191: "/",
}

def _window_label(title):
    """Shorten a window title to something that fits the puck."""
    if not title:
        return ""
    for sep in (" - ", " — ", " | "):
        if sep in title:
            title = title.split(sep)[0]
    return title.strip().lstrip("✳◑●* ").strip()


# Long enough to name the device, short enough that the puck's label does not
# outrun its capsule. "SteelSeries Sonar - Microphone " becomes "SteelSeries
# Sonar": the vendor half is what the user recognises, the channel half is
# what every device repeats.
MIC_NAME_CHARS = 18


def no_audio_label(name):
    """What the puck says when the microphone is not delivering audio."""
    if not name:
        return "No microphone found"
    name = name.split(" - ")[0].strip()
    if len(name) > MIC_NAME_CHARS:
        name = name[:MIC_NAME_CHARS - 1].rstrip() + "…"
    return f"No mic — {name}"


MODS = {
    "ctrl_l": "ctrl", "ctrl_r": "ctrl", "ctrl": "ctrl",
    "alt_l": "alt", "alt_r": "alt", "alt_gr": "alt", "alt": "alt",
    "shift_l": "shift", "shift_r": "shift", "shift": "shift",
    "cmd_l": "cmd", "cmd_r": "cmd", "cmd": "cmd",
}


class HotkeyWatcher:
    """Fires once per physical press of the combo.

    pynput's GlobalHotKeys re-fires on Windows key auto-repeat, so holding the
    combo toggles recording dozens of times a second. This tracks the trigger
    key's own up/down state and ignores repeats until it is actually released.
    """

    def __init__(self, combo, callback, on_release=None):
        self.callback = callback
        self.release_callback = on_release
        tokens = [t.strip().strip("<>").lower() for t in combo.split("+") if t.strip()]
        mods, trigger = [], None
        for tok in tokens:
            if tok in MODS:
                mods.append(MODS[tok])
            else:
                trigger = tok
        if trigger is None and mods:          # combo was modifiers only
            trigger = mods.pop()
        self.mods = set(mods)
        self.trigger = trigger
        self.held = set()
        self.trigger_down = False
        self.last_fire = 0.0
        self.listener = None

    def _name(self, key):
        # Deliberately not using Listener.canonical(): it rewrites Key.space into
        # a KeyCode with no usable char, so the trigger key silently resolves to
        # None and the hotkey never fires.
        if isinstance(key, keyboard.Key):
            return key.name.lower()
        if isinstance(key, keyboard.KeyCode):
            if key.char and key.char.isprintable():
                return key.char.lower()
            # Ctrl+letter arrives as a control character, and punctuation keys
            # arrive with char=None entirely; recover both from the vk.
            if key.vk is not None:
                if 65 <= key.vk <= 90:
                    return chr(key.vk).lower()
                if 48 <= key.vk <= 57:
                    return chr(key.vk)
                if key.vk in OEM_VK:
                    return OEM_VK[key.vk]
        return None

    def _on_press(self, key):
        name = self._name(key)
        if name is None:
            return
        if name in MODS:
            self.held.add(MODS[name])
            return
        if name != self.trigger:
            return
        if self.trigger_down:                 # auto-repeat, not a new press
            return
        self.trigger_down = True
        if not self.mods.issubset(self.held):
            return
        now = time.time()
        if now - self.last_fire < 0.25:
            return
        self.last_fire = now
        self.callback()

    def _on_release(self, key):
        name = self._name(key)
        if name is None:
            return
        if name in MODS:
            self.held.discard(MODS[name])
        elif name == self.trigger:
            was_down = self.trigger_down
            self.trigger_down = False
            if was_down and self.release_callback:
                self.release_callback()

    def start(self):
        kwargs = dict(on_press=self._on_press, on_release=self._on_release)
        # Swallow the trigger so the chord does not also land in whatever the
        # user is typing into. See vfplatform.hotkey_interceptor.
        intercept = vfplatform.hotkey_interceptor(self.trigger, self.mods)
        if intercept is not None:
            kwargs["darwin_intercept"] = intercept
        self.listener = keyboard.Listener(**kwargs)
        self.listener.start()
        return self.listener


def _spawn(script):
    """Run one of the Tk windows as a separate process."""
    subprocess.Popen([sys.executable, str(script)], cwd=str(vfcore.HERE),
                     start_new_session=True)


def _script(stem):
    """The launcher for `stem`, named the way this platform names it."""
    return f"{stem}.cmd" if vfplatform.IS_WIN else f"{stem}.sh"


def restart_daemon():
    """Relaunch via puckctl, which stops us and starts a fresh process."""
    if vfplatform.IS_WIN:
        ctl = vfcore.HERE / "puckctl.ps1"
        subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(ctl), "restart"],
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS,
        )
        return
    subprocess.Popen([str(vfcore.HERE / "puckctl.sh"), "restart"],
                     start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    global _SOUNDS
    cfg = vfcore.load_config()
    _SOUNDS = bool(cfg.get("sounds", True))

    if "--list-devices" in sys.argv:
        print(sd.query_devices())
        return

    vfcore.log(f"starting - hotkey={cfg['hotkey']} model={cfg['model']} "
               f"mic={cfg['mic']} gain={cfg['gain']:.2f} vad={cfg['vad_threshold']}")
    names = vfcore.known_names(cfg)
    if names:
        # Which names Whisper will actually hear about is the one thing
        # about the list the user cannot see from the file, so say it.
        heard = len(vfcore.prompt_names(names, cfg.get("initial_prompt") or ""))
        rest = (f"; the other {len(names) - heard} reach the polish model only"
                if heard < len(names) else "")
        vfcore.log(f"names: {heard} of {len(names)} fit Whisper's prompt{rest}")

    engine = Engine(cfg)
    widget = None
    tray = None
    if cfg.get('polish_always'):
        # Load the local polish model alongside Whisper, so the first
        # dictation is not the one that pays for it.
        vfinstruct.warm_local(cfg)

    def status():
        if not engine.ready:
            return "loading"
        if engine.recording:
            return "listening"
        return "busy" if engine.busy else "ready"

    def open_settings():
        if widget is None:
            return
        root = getattr(widget, "root", None)
        if root is None:
            # Tk and the puck's NSApplication cannot both own the main thread,
            # so on macOS Settings gets a process of its own.
            _spawn(vfcore.HERE / "vfsettings.py")
            return
        from vfsettings import SettingsWindow
        SettingsWindow(root, vfcore.load_config(), on_save=restart_daemon)

    def toggle_always():
        if widget:
            widget.toggle_always()

    def persist_always(value):
        c = vfcore.load_config()
        c["widget_always"] = bool(value)
        vfcore.save_config(c)

    def toggle_follow():
        if widget:
            widget.toggle_follow()

    def persist_follow(value):
        c = vfcore.load_config()
        c["widget_follow"] = bool(value)
        vfcore.save_config(c)

    def persist_anchor(value):
        c = vfcore.load_config()
        c["widget_anchor"] = value
        vfcore.save_config(c)

    def persist_pos(x, y):
        c = vfcore.load_config()
        c["widget_pos"] = [int(x), int(y)]
        vfcore.save_config(c)

    def quit_all():
        vfcore.log("quit requested from menu")
        if tray:
            tray.stop()
        if widget:
            widget.post("quit")
        if cfg.get("polish_always"):
            # The polish model was pinned resident for Puck's sake; give the
            # video memory back now that nothing will ask for it.
            vfinstruct.release_local(cfg)
        threading.Timer(0.6, lambda: os._exit(0)).start()

    actions = {
        "settings": open_settings,
        "calibrate": lambda: vfplatform.open_path(vfcore.HERE / _script("calibrate")),
        "mictest": lambda: vfplatform.open_path(vfcore.HERE / _script("mictest")),
        "always": toggle_always,
        "reset_pos": lambda: widget and widget.reset_position(),
        "cancel": engine.cancel,
        "undo": engine.undo_last,
        "recent": lambda: list(engine.recent),
        "paste_recent": engine.paste_recent,
        "follow": toggle_follow,
        "open_folder": lambda: vfplatform.open_path(vfcore.HERE),
        "restart": restart_daemon,
        "quit": quit_all,
    }

    if cfg["widget"]:
        try:
            if vfplatform.IS_MAC:
                # Native NSPanel: real transparency, real rounded corners, and
                # it can never take focus. See vfpanel.py and PORTING-MACOS.md
                # section 3, architecture B.
                from vfpanel import MacPuck as Widget
            else:
                from vfwidget import Widget
            # The widget flips its own always-on state, so its "always" hook just
            # persists the new value; the tray's hook has to do the flipping.
            widget = Widget(cfg, on_menu={**actions, "moved": persist_pos,
                                          "always": persist_always,
                                          "follow": persist_follow,
                                          "anchor": persist_anchor})
            engine.widget = widget
        except Exception as exc:
            vfcore.log(f"widget unavailable ({exc}), running headless")

    def schedule(fn):
        root = getattr(widget, "root", None)
        if root is not None:
            root.after(0, fn)
        else:
            fn()

    if vfplatform.IS_MAC:
        # pystray's darwin backend and Tk-Aqua both want to own
        # NSApplication on the main thread, so they cannot coexist. The
        # puck's right-click menu is a superset of the tray menu, so nothing
        # functional is lost. See PORTING-MACOS.md section 2, risk 2.
        vfcore.log("tray skipped on macOS; use the puck's right-click menu")
    try:
        if vfplatform.IS_MAC:
            raise RuntimeError("tray disabled on macOS")
        from vftray import Tray
        tray = Tray(actions, schedule,
                    lambda: {"status": status(),
                             "always": widget.always if widget else False,
                             "follow": widget.follow if widget else False})
        tray.start()
        engine.tray = tray
    except Exception as exc:
        vfcore.log(f"tray unavailable ({exc})")

    threading.Thread(target=engine.load_model, daemon=True).start()

    # First run: no config yet, so walk the user through picking a device,
    # calibrating and choosing a hotkey. It reuses the engine's model for the
    # scoring pass rather than loading a second copy into VRAM.
    if widget is not None and not vfcore.CONFIG_PATH.exists():
        root = getattr(widget, "root", None)
        if root is None:
            # Separate process on macOS, so it cannot share the daemon's model
            # - it loads its own for the scoring pass.
            _spawn(vfcore.HERE / "vfonboard.py")
        else:
            def show_onboarding():
                try:
                    from vfonboard import OnboardingWindow
                    OnboardingWindow(root, on_done=restart_daemon,
                                     get_model=lambda: engine.model)
                except Exception as exc:
                    vfcore.log(f"onboarding failed to open: {exc}")
            root.after(400, show_onboarding)

    watcher = HotkeyWatcher(cfg["hotkey"], engine.on_hotkey_press,
                            on_release=engine.on_hotkey_release)
    listener = watcher.start()
    vfcore.log(f"hotkey armed: mods={sorted(watcher.mods)} trigger={watcher.trigger}")

    if widget:
        widget.run()
    else:
        listener.join()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        vfcore.log("stopped")
