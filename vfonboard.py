"""First-run onboarding for Puck.

Shown when config.json is absent. A GUI wrapper over logic that already exists
in mictest.py and calibrate.py - it writes the same config keys and invents no
new behaviour.

Three steps, all skippable: pick a microphone, read four sentences so the input
gain and voice sensitivity can be tuned, choose a hotkey.

Threading: audio callbacks and the scoring pass run off the main thread and
communicate through queues drained by after() loops, the same discipline the
puck uses.
"""
import queue
import threading
import time
import tkinter as tk

import numpy as np

import vfcore
import vfhotkey
from vftheme import (BG, SURFACE, FIELD, EDGE, TEXT, MUTED, DIM,
                     LIVE, BUSY, GOOD, WARN, FONT, FONT_MONO,
                     SIZE_BODY, SIZE_HELP)

WIN_W, WIN_H = 520, 470
PAD_X, PAD_Y = 24, 22
STEPS = 3

TICK_W, TICK_H = 22, 3
SEG_COUNT = 12
SEG_W, SEG_H, SEG_GAP = 8, 14, 2
METER_FULL = 0.16
TARGET_RMS = 0.075

# mictest's thresholds, unchanged.
GOOD_LEVEL, QUIET_LEVEL, SILENT_LEVEL = 0.02, 0.005, 0.0005
PROBE_SECONDS = 0.8

SENTENCES = [
    "Can you check the git status and commit these changes to the main branch?",
    "Refactor the authentication middleware and add unit tests for the login flow.",
    "The build is failing with a TypeScript error in the components directory.",
    "Run npm install and then start the development server on port three thousand.",
]

INTRO = {
    1: "Pick the device that actually hears you. Virtual devices often carry no audio.",
    2: "Speak at the volume you would actually use. Don't project — over-enunciating "
       "makes the calibration wrong.",
    3: "Pick something that types nothing in a terminal.",
}
TITLES = {
    1: "Which microphone hears you?",
    2: "Read four sentences",
    3: "Pick your hotkey",
}


def verdict_for(level):
    if level >= GOOD_LEVEL:
        return "good", GOOD
    if level >= QUIET_LEVEL:
        return "quiet", WARN
    if level >= SILENT_LEVEL:
        return "very quiet", WARN
    return "silent", MUTED


class OnboardingWindow(vfhotkey.HotkeyCaptureMixin):
    """get_model returns the daemon's loaded vfwhisper backend, or None.

    Reusing the daemon's model keeps a second copy out of VRAM. If it is not
    ready, step 2 still measures level and sets a gain, it just cannot score
    candidate settings by word error rate.
    """

    def __init__(self, parent, on_done=None, get_model=None):
        self.on_done = on_done
        self.get_model = get_model or (lambda: None)
        self.step = 1
        self.result = {}
        self.rms_q = queue.Queue()
        self.msg_q = queue.Queue()
        self.stream = None
        self._poll_job = None
        self.samples = []
        self.recording = False
        self._rec_chunks = []
        self.sentence_i = 0

        self.win = tk.Toplevel(parent)
        self.win.title("Welcome to Puck")
        self.win.configure(bg=SURFACE)
        self.win.resizable(False, False)
        self.win.geometry(f"{WIN_W}x{WIN_H}")
        self.win.attributes("-topmost", True)
        self.win.protocol("WM_DELETE_WINDOW", self.finish)

        self._build_chrome()
        self._render()
        self.win.update_idletasks()
        self._centre()
        self._drain()

    # -- chrome ------------------------------------------------------------
    def _centre(self):
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        self.win.geometry(f"+{(sw - WIN_W) // 2}+{max(20, (sh - WIN_H) // 3)}")

    def _build_chrome(self):
        head = tk.Frame(self.win, bg=SURFACE)
        head.pack(fill="x", padx=PAD_X, pady=(PAD_Y, 0))
        self.ticks = []
        for _ in range(STEPS):
            c = tk.Canvas(head, width=TICK_W, height=TICK_H, bg=SURFACE,
                          highlightthickness=0)
            c.pack(side="left", padx=(0, 4))
            self.ticks.append(c.create_rectangle(0, 0, TICK_W, TICK_H,
                                                 fill=EDGE, outline=""))
            self.ticks[-1] = (c, self.ticks[-1])
        self.step_label = tk.Label(head, bg=SURFACE, fg=MUTED,
                                   font=(FONT, SIZE_HELP))
        self.step_label.pack(side="left", padx=(8, 0))

        self.title = tk.Label(self.win, bg=SURFACE, fg=TEXT, anchor="w",
                              font=(FONT, 14))
        self.title.pack(fill="x", padx=PAD_X, pady=(12, 2))
        self.intro = tk.Label(self.win, bg=SURFACE, fg=MUTED, anchor="w",
                              justify="left", wraplength=WIN_W - 2 * PAD_X,
                              font=(FONT, SIZE_BODY))
        self.intro.pack(fill="x", padx=PAD_X)

        self.actions = tk.Frame(self.win, bg=SURFACE)
        self.actions.pack(side="bottom", fill="x", padx=PAD_X, pady=(0, PAD_Y))
        self.stage = tk.Frame(self.win, bg=SURFACE)
        self.stage.pack(fill="both", expand=True, padx=PAD_X, pady=12)

    def _button(self, parent, text, command, kind="normal"):
        colours = {"normal": (FIELD, TEXT), "primary": (SURFACE, BUSY),
                   "finish": (SURFACE, GOOD), "link": (SURFACE, MUTED)}
        bg, fg = colours[kind]
        return tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                         activebackground=FIELD, activeforeground=TEXT,
                         font=(FONT, SIZE_BODY),
                         relief="flat" if kind == "link" else "solid",
                         bd=0 if kind == "link" else 1,
                         highlightthickness=0, padx=12, pady=4, cursor="hand2")

    def _set_ticks(self):
        for i, (canvas, item) in enumerate(self.ticks, start=1):
            colour = GOOD if i < self.step else (BUSY if i == self.step else EDGE)
            canvas.itemconfig(item, fill=colour)
        self.step_label.configure(text=f"Step {self.step} of {STEPS}")

    # -- step routing ------------------------------------------------------
    def _render(self):
        self._stop_meter()
        for w in self.stage.winfo_children():
            w.destroy()
        for w in self.actions.winfo_children():
            w.destroy()
        self._set_ticks()
        self.title.configure(text=TITLES[self.step])
        self.intro.configure(text=INTRO[self.step])
        {1: self._step_mic, 2: self._step_read, 3: self._step_hotkey}[self.step]()

    def _advance(self):
        if self.step < STEPS:
            self.step += 1
            self._render()
        else:
            self.finish()

    def _back(self):
        if self.step > 1:
            self.step -= 1
            self._render()

    # -- step 1: microphone ------------------------------------------------
    def _step_mic(self):
        self.device_rows = {}
        self.selected_mic = self.result.get("mic")

        holder = tk.Frame(self.stage, bg=BG, highlightbackground=EDGE,
                          highlightthickness=1)
        holder.pack(fill="both", expand=True)
        self.device_list = tk.Frame(holder, bg=BG)
        self.device_list.pack(fill="both", expand=True, padx=8, pady=8)

        tk.Label(self.device_list, text="probing devices…", bg=BG, fg=MUTED,
                 font=(FONT, SIZE_BODY)).pack(anchor="w")

        self.mic_meter = self._meter_strip(self.stage)
        self._button(self.actions, "Skip", self._advance, "link").pack(side="left")
        self.mic_next = self._button(self.actions, "Continue", self._use_selected,
                                     "primary")
        self.mic_next.pack(side="right")

        threading.Thread(target=self._probe_devices, daemon=True).start()

    def _meter_strip(self, parent):
        panel = tk.Frame(parent, bg=BG, highlightbackground=EDGE,
                         highlightthickness=1)
        panel.pack(fill="x", pady=(10, 0))
        row = tk.Frame(panel, bg=BG)
        row.pack(fill="x", padx=10, pady=8)
        canvas = tk.Canvas(row, width=SEG_COUNT * (SEG_W + SEG_GAP),
                           height=SEG_H, bg=BG, highlightthickness=0)
        canvas.pack(side="left")
        segs = [canvas.create_rectangle(i * (SEG_W + SEG_GAP), 0,
                                        i * (SEG_W + SEG_GAP) + SEG_W, SEG_H,
                                        fill=EDGE, outline="")
                for i in range(SEG_COUNT)]
        readout = tk.Label(row, text="rms 0.000", bg=BG, fg=MUTED,
                           font=(FONT_MONO, SIZE_HELP))
        readout.pack(side="left", padx=(10, 0))
        self._meter = (canvas, segs, readout)
        return panel

    def _probe_devices(self):
        try:
            import sounddevice as sd
        except Exception:
            self.msg_q.put(("devices", []))
            return
        seen, found = set(), []
        try:
            devices = sd.query_devices()
        except Exception:
            devices = []
        for i, d in enumerate(devices):
            if d["max_input_channels"] <= 0:
                continue
            name = d["name"].strip()
            if name in seen:
                continue
            seen.add(name)
            try:
                audio = sd.rec(int(PROBE_SECONDS * vfcore.SAMPLE_RATE),
                               samplerate=vfcore.SAMPLE_RATE, channels=1,
                               dtype="float32", device=i)
                sd.wait()
                level = vfcore.rms(audio.flatten())
            except Exception:
                continue
            found.append((i, name, level))
        found.sort(key=lambda r: -r[2])
        self.msg_q.put(("devices", found))

    def _show_devices(self, found):
        for w in self.device_list.winfo_children():
            w.destroy()
        if not found:
            tk.Label(self.device_list, text="No input devices responded.",
                     bg=BG, fg=MUTED, font=(FONT, SIZE_BODY)).pack(anchor="w")
            return
        for idx, name, level in found:
            row = tk.Frame(self.device_list, bg=BG, cursor="hand2")
            row.pack(fill="x", pady=1)
            label = tk.Label(row, text=f"[{idx}] {name[:34]}", bg=BG, fg=TEXT,
                             font=(FONT, SIZE_BODY), anchor="w", width=32)
            label.pack(side="left")
            bar = tk.Canvas(row, width=96, height=6, bg=BG, highlightthickness=0)
            bar.pack(side="left", padx=8)
            bar.create_rectangle(0, 0, 96, 6, fill=EDGE, outline="")
            filled = int(min(1.0, level / METER_FULL) * 96)
            text, colour = verdict_for(level)
            if filled > 0:
                bar.create_rectangle(0, 0, filled, 6, fill=colour, outline="")
            verdict = tk.Label(row, text=text, bg=BG, fg=colour,
                               font=(FONT, SIZE_HELP), anchor="w", width=10)
            verdict.pack(side="left")
            self.device_rows[idx] = (row, label, bar, verdict, name)
            for w in (row, label, verdict):
                w.bind("<Button-1>", lambda _e, i=idx: self._select_device(i))
        self._select_device(found[0][0])

    def _select_device(self, idx):
        self.selected_mic = idx
        for i, (row, label, bar, verdict, _name) in self.device_rows.items():
            bg = FIELD if i == idx else BG
            row.configure(bg=bg)
            label.configure(bg=bg)
            bar.configure(bg=bg)
            verdict.configure(bg=bg)
        name = self.device_rows[idx][4]
        self.mic_next.configure(text=f"Use [{idx}] {name[:18]}")
        self._restart_meter(idx)

    def _use_selected(self):
        if self.selected_mic is not None:
            self.result["mic"] = self.selected_mic
            self.result["mic_name"] = vfcore.device_name(self.selected_mic)
        self._advance()

    # -- live meter --------------------------------------------------------
    def _restart_meter(self, device):
        self._stop_meter()
        try:
            import sounddevice as sd
        except Exception:
            return

        def cb(indata, frames, time_info, status):
            rms = vfcore.rms(indata[:, 0])
            self.rms_q.put(rms)
            if self.recording:
                self._rec_chunks.append(indata.copy())

        try:
            kwargs = dict(samplerate=vfcore.SAMPLE_RATE, channels=1,
                          dtype="float32", callback=cb, blocksize=1024)
            if device is not None:
                kwargs["device"] = int(device)
            self.stream = sd.InputStream(**kwargs)
            self.stream.start()
        except Exception as exc:
            vfcore.log(f"onboarding meter unavailable: {exc}")
            self.stream = None

    def _stop_meter(self):
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def _paint_meter(self, rms):
        if not hasattr(self, "_meter"):
            return
        canvas, segs, readout = self._meter
        try:
            lit = round(min(1.0, rms / METER_FULL) * SEG_COUNT)
            for i, seg in enumerate(segs):
                colour = EDGE
                if i < lit:
                    colour = LIVE if i >= SEG_COUNT - 2 else GOOD
                canvas.itemconfig(seg, fill=colour)
            readout.configure(text=f"rms {rms:.3f}")
        except tk.TclError:
            pass

    # -- step 2: read sentences -------------------------------------------
    def _step_read(self):
        self.sentence_i = len(self.samples)
        panel = tk.Frame(self.stage, bg=BG, highlightbackground=EDGE,
                         highlightthickness=1)
        panel.pack(fill="x")
        self.sentence_no = tk.Label(panel, bg=BG, fg=BUSY, anchor="w",
                                    font=(FONT_MONO, SIZE_HELP))
        self.sentence_no.pack(fill="x", padx=12, pady=(10, 2))
        self.sentence_lbl = tk.Label(panel, bg=BG, fg=TEXT, anchor="w",
                                     justify="left", wraplength=WIN_W - 2 * PAD_X - 24,
                                     font=(FONT, 11))
        self.sentence_lbl.pack(fill="x", padx=12, pady=(0, 10))

        row = tk.Frame(self.stage, bg=SURFACE)
        row.pack(fill="x", pady=(10, 0))
        self.rec_btn = tk.Button(row, text="Start recording", command=self._toggle_record,
                                 bg=SURFACE, fg=LIVE, activebackground=FIELD,
                                 activeforeground=TEXT, font=(FONT, SIZE_BODY),
                                 relief="solid", bd=1, highlightthickness=0,
                                 padx=12, pady=4, cursor="hand2")
        self.rec_btn.pack(side="left")
        self.rec_info = tk.Label(row, text="", bg=SURFACE, fg=MUTED,
                                 font=(FONT_MONO, SIZE_HELP))
        self.rec_info.pack(side="left", padx=(10, 0))

        self.done_list = tk.Frame(self.stage, bg=SURFACE)
        self.done_list.pack(fill="both", expand=True, pady=(10, 0))

        self.progress = tk.Label(self.stage, text="", bg=SURFACE, fg=MUTED,
                                 anchor="w", font=(FONT, SIZE_HELP))
        self.progress.pack(fill="x")

        self._button(self.actions, "Back", self._back, "link").pack(side="left")
        self._button(self.actions, "Skip", self._advance, "link").pack(side="left",
                                                                      padx=(8, 0))
        self.read_next = self._button(self.actions, "Continue", self._score,
                                      "primary")
        self.read_next.pack(side="right")

        self._restart_meter(self.result.get("mic"))
        self._refresh_sentence()

    def _refresh_sentence(self):
        done = len(self.samples)
        for w in self.done_list.winfo_children():
            w.destroy()
        for i, (_sent, _audio, level, dur) in enumerate(self.samples):
            row = tk.Frame(self.done_list, bg=SURFACE)
            row.pack(fill="x", pady=1)
            tk.Label(row, text="✓", bg=SURFACE, fg=GOOD,
                     font=(FONT, SIZE_BODY)).pack(side="left")
            tk.Label(row, text=f" sentence {i + 1}", bg=SURFACE, fg=MUTED,
                     font=(FONT, SIZE_HELP)).pack(side="left")
            tk.Label(row, text=f"{dur:.1f}s · rms {level:.3f}", bg=SURFACE,
                     fg=DIM, font=(FONT_MONO, SIZE_HELP)).pack(side="right")
        if done >= len(SENTENCES):
            self.sentence_no.configure(text="ALL SENTENCES RECORDED")
            self.sentence_lbl.configure(text="Continue to tune your settings.")
            self.rec_btn.configure(state="disabled")
            return
        self.sentence_no.configure(text=f"SENTENCE {done + 1} OF {len(SENTENCES)}")
        self.sentence_lbl.configure(text=SENTENCES[done])

    def _toggle_record(self):
        if not self.recording:
            self._rec_chunks = []
            self.recording = True
            self._rec_started = time.time()
            self.rec_btn.configure(text="● Recording — press to stop", fg=LIVE)
            return
        self.recording = False
        self.rec_btn.configure(text="Start recording", fg=LIVE)
        if not self._rec_chunks:
            return
        audio = np.concatenate(self._rec_chunks, axis=0).flatten()
        dur = len(audio) / vfcore.SAMPLE_RATE
        if dur < 0.4:
            self.rec_info.configure(text="too short")
            return
        idx = len(self.samples)
        self.samples.append((SENTENCES[idx], audio, vfcore.rms(audio), dur))
        self.rec_info.configure(text="")
        self._refresh_sentence()

    def _score(self):
        if not self.samples:
            self._advance()
            return
        self.read_next.configure(state="disabled")
        self.progress.configure(text="Scoring candidate settings…")
        threading.Thread(target=self._score_worker, daemon=True).start()

    def _score_worker(self):
        """calibrate.py's grid search, reusing the daemon's already-loaded model."""
        speech = float(np.median([s[2] for s in self.samples]))
        base_gain = max(1.0, min(12.0, TARGET_RMS / speech)) if speech > 0 else 1.0
        model = self.get_model()
        if model is None:
            self.msg_q.put(("scored", {"gain": round(base_gain, 2),
                                       "vad_threshold": 0.3,
                                       "speech_level": speech,
                                       "note": "model unavailable; level-based settings"}))
            return
        gains = sorted({1.0, round(base_gain * 0.7, 2), round(base_gain, 2),
                        round(base_gain * 1.4, 2)})
        gains = [g for g in gains if 1.0 <= g <= 14.0]
        vads = [0.15, 0.3, 0.5]
        total = len(gains) * len(vads)
        results, n = [], 0
        for gain in gains:
            for vad in vads:
                errs = []
                for sentence, audio, _lvl, _dur in self.samples:
                    try:
                        # A vfwhisper backend, shared with the daemon rather
                        # than loaded a second time - so this speaks its
                        # interface, not faster-whisper's.
                        hyp = model.transcribe(
                            vfcore.apply_gain(audio, gain), language="en",
                            beam_size=5,
                            vad=dict(threshold=vad,
                                     min_silence_duration_ms=500),
                            condition_on_previous_text=False)
                    except Exception:
                        hyp = ""
                    errs.append(vfcore.word_error_rate(sentence, hyp))
                n += 1
                self.msg_q.put(("progress", f"Scoring {n}/{total}…"))
                results.append((float(np.mean(errs)), gain, vad))
        results.sort(key=lambda r: (r[0], r[1]))
        wer, gain, vad = results[0]
        self.msg_q.put(("scored", {"gain": gain, "vad_threshold": vad,
                                   "speech_level": speech,
                                   "note": f"{(1 - wer) * 100:.0f}% word accuracy"}))

    # -- step 3: hotkey ----------------------------------------------------
    def _step_hotkey(self):
        self.hotkey_var = tk.StringVar(
            value=self.result.get("hotkey", vfcore.DEFAULTS["hotkey"]))
        self.field = tk.Frame(self.stage, bg=BG, height=58,
                              highlightbackground=EDGE, highlightthickness=1)
        self.field.pack(fill="x")
        self.field.pack_propagate(False)
        self.hotkey_lbl = tk.Label(self.field, textvariable=self.hotkey_var,
                                   bg=BG, fg=TEXT, font=(FONT_MONO, 13),
                                   cursor="hand2")
        self.hotkey_lbl.pack(expand=True)
        self.hotkey_lbl.bind("<Button-1>", lambda _e: self.start_capture())
        self.field.bind("<Button-1>", lambda _e: self.start_capture())

        self.capture_hint = tk.Label(self.stage, text="click the box, then press keys",
                                     bg=SURFACE, fg=MUTED, anchor="w",
                                     font=(FONT, SIZE_HELP))
        self.capture_hint.pack(fill="x", pady=(6, 0))

        self.warn_box = tk.Frame(self.stage, bg=SURFACE)
        self.warn_box.pack(fill="x", pady=(8, 0))

        chips = tk.Frame(self.stage, bg=SURFACE)
        chips.pack(fill="x", pady=(12, 0))
        tk.Label(chips, text="SAFE CHOICES", bg=SURFACE, fg=MUTED,
                 font=(FONT, SIZE_HELP, "bold")).pack(anchor="w")
        row = tk.Frame(chips, bg=SURFACE)
        row.pack(fill="x", pady=(4, 0))
        for choice in vfhotkey.SAFE_CHOICES:
            tk.Label(row, text=choice, bg=FIELD, fg=MUTED,
                     font=(FONT_MONO, SIZE_HELP), padx=6, pady=2).pack(side="left",
                                                                       padx=(0, 6))

        self._button(self.actions, "Back", self._back, "link").pack(side="left")
        self._button(self.actions, "Finish", self.finish, "finish").pack(side="right")
        self._show_warning(vfhotkey.risky(self.hotkey_var.get()))

    def on_capture_state(self, active):
        try:
            self.field.configure(highlightbackground=BUSY if active else EDGE)
            self.capture_hint.configure(
                text="listening for keys…" if active else "click the box, then press keys",
                fg=BUSY if active else MUTED)
        except tk.TclError:
            pass

    def on_hotkey_captured(self, combo):
        self.result["hotkey"] = combo
        self._show_warning(vfhotkey.risky(combo))

    def _show_warning(self, warning):
        for w in self.warn_box.winfo_children():
            w.destroy()
        if not warning:
            return
        title, body = warning
        panel = tk.Frame(self.warn_box, bg=FIELD)
        panel.pack(fill="x")
        tk.Frame(panel, bg=WARN, width=3).pack(side="left", fill="y")
        inner = tk.Frame(panel, bg=FIELD)
        inner.pack(side="left", fill="x", expand=True, padx=10, pady=8)
        tk.Label(inner, text=title, bg=FIELD, fg=TEXT, anchor="w",
                 font=(FONT, SIZE_BODY)).pack(fill="x")
        tk.Label(inner, text=body, bg=FIELD, fg=MUTED, anchor="w", justify="left",
                 wraplength=WIN_W - 2 * PAD_X - 40,
                 font=(FONT, SIZE_HELP)).pack(fill="x")

    # -- queue drain -------------------------------------------------------
    def _drain(self):
        latest = None
        try:
            while True:
                latest = self.rms_q.get_nowait()
        except queue.Empty:
            pass
        if latest is not None:
            self._paint_meter(latest)

        if self.recording and hasattr(self, "rec_info"):
            secs = time.time() - self._rec_started
            try:
                self.rec_info.configure(
                    text=f"{int(secs) // 60}:{int(secs) % 60:02d} · rms "
                         f"{latest or 0:.3f}")
            except tk.TclError:
                pass

        try:
            while True:
                kind, payload = self.msg_q.get_nowait()
                if kind == "devices":
                    self._show_devices(payload)
                elif kind == "progress":
                    self.progress.configure(text=payload)
                elif kind == "scored":
                    self.result.update({k: v for k, v in payload.items()
                                        if k != "note"})
                    self.progress.configure(text=payload.get("note", ""))
                    self._advance()
        except queue.Empty:
            pass
        except tk.TclError:
            return
        self._poll_job = self.win.after(50, self._drain)

    # -- finish ------------------------------------------------------------
    def finish(self):
        self._stop_meter()
        cfg = vfcore.load_config()
        for key in ("mic", "gain", "vad_threshold", "speech_level", "hotkey"):
            if key in self.result:
                cfg[key] = self.result[key]
        vfcore.save_config(cfg)
        vfcore.log(f"onboarding complete: {self.result}")
        try:
            self.win.destroy()
        except tk.TclError:
            pass
        if self.on_done:
            self.on_done()


if __name__ == "__main__":
    # Same reason as vfsettings: its own process on macOS.
    import tkinter as _tk
    _root = _tk.Tk()
    _root.withdraw()
    OnboardingWindow(_root, on_done=lambda: _root.after(200, _root.destroy))
    _root.mainloop()
