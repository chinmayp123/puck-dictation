"""Settings window for Puck.

Opened from the tray icon or the puck's right-click menu. Must be constructed
on the tkinter main thread. Saving writes config.json and asks the daemon to
restart, since model / microphone / hotkey changes need a fresh process.

The live input meter opens its own short-lived audio stream while the window is
visible. Its callback only ever touches a queue - the widgets are updated from
an after() loop on the main thread.
"""
import os
import queue
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import vfcore
import vfhotkey
from vftheme import (BG, SURFACE, FIELD, EDGE, TEXT, MUTED, DIM,
                     LIVE, BUSY, GOOD, WARN, FONT, FONT_MONO,
                     SIZE_BODY, SIZE_HEAD, SIZE_HELP)

WIN_W, WIN_H = 460, 770
PAD = 16
LABEL_COL = 116
TITLE_H = 34
ROW_GAP = 6

MODELS = ["tiny", "base", "small", "medium", "turbo", "large-v3"]

# Live meter
SEGMENTS = 27
SEG_W, SEG_H, SEG_GAP = 8, 22, 2
METER_FULL = 0.16
METER_TARGET = 0.075

HELP_VAD = "Lower picks up quieter speech but hears more noise."
HELP_MODEL = "turbo is the best fit for an 8 GB card. large-v3 may not fit."
HELP_HOTKEY = ("Avoid Ctrl+letter (types control characters in terminals) "
               "and anything with Alt+Space (opens the window menu).")
HELP_METER = ("Speak normally. Raise the boost until you sit at the amber "
              "mark; red means clipping.")


class SettingsWindow(vfhotkey.HotkeyCaptureMixin):
    def __init__(self, parent, cfg, on_save):
        self.cfg = dict(cfg)
        self.on_save = on_save
        self.rms_q = queue.Queue()
        self.stream = None
        self._poll_job = None

        self.win = tk.Toplevel(parent)
        self.win.title("Puck settings")
        self.win.configure(bg=SURFACE)
        self.win.resizable(False, False)
        self.win.attributes("-topmost", True)
        self.win.geometry(f"{WIN_W}x{WIN_H}")
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self._init_styles()
        self._build_title()
        self._build_buttonbar()      # packed to the bottom before the body
        self._build_body()

        self._start_meter()
        self.win.bind("<Escape>", lambda _e: self.close())
        self.win.update_idletasks()
        self._centre()

    # -- chrome ------------------------------------------------------------
    def _init_styles(self):
        st = ttk.Style(self.win)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure("TCombobox", fieldbackground=FIELD, background=FIELD,
                     foreground=TEXT, arrowcolor=MUTED, bordercolor=EDGE,
                     lightcolor=EDGE, darkcolor=EDGE, selectbackground=FIELD,
                     selectforeground=TEXT, padding=6)
        st.map("TCombobox",
               fieldbackground=[("readonly", FIELD), ("disabled", FIELD)],
               background=[("readonly", FIELD), ("active", FIELD)],
               foreground=[("readonly", TEXT)],
               selectbackground=[("readonly", FIELD)],
               selectforeground=[("readonly", TEXT)],
               bordercolor=[("readonly", EDGE)],
               arrowcolor=[("readonly", MUTED)])
        self.win.option_add("*TCombobox*Listbox.background", FIELD)
        self.win.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.win.option_add("*TCombobox*Listbox.selectBackground", BUSY)
        self.win.option_add("*TCombobox*Listbox.selectForeground", BG)
        st.configure("VF.Horizontal.TScale", background=SURFACE,
                     troughcolor=EDGE, bordercolor=EDGE,
                     lightcolor=TEXT, darkcolor=TEXT)

    def _build_title(self):
        strip = tk.Frame(self.win, bg=BG, height=TITLE_H)
        strip.pack(side="top", fill="x")
        strip.pack_propagate(False)
        dot = tk.Canvas(strip, width=8, height=8, bg=BG, highlightthickness=0)
        dot.create_oval(0, 0, 8, 8, fill=DIM, outline="")
        dot.pack(side="left", padx=(12, 8))
        tk.Label(strip, text="Puck settings", bg=BG, fg=MUTED,
                 font=(FONT, SIZE_BODY)).pack(side="left")
        tk.Frame(self.win, bg=EDGE, height=1).pack(side="top", fill="x")

    def _build_buttonbar(self):
        tk.Frame(self.win, bg=EDGE, height=1).pack(side="bottom", fill="x")
        bar = tk.Frame(self.win, bg=SURFACE)
        bar.pack(side="bottom", fill="x", padx=PAD, pady=12)
        self._button(bar, "Microphone test",
                     lambda: self._launch("mictest.cmd")).pack(side="left")
        self._button(bar, "Recalibrate",
                     lambda: self._launch("calibrate.cmd")).pack(side="left", padx=6)
        self._button(bar, "Save & restart", self._save,
                     primary=True).pack(side="right")
        self._button(bar, "Cancel", self.close).pack(side="right", padx=6)

    def _button(self, parent, text, command, primary=False):
        return tk.Button(
            parent, text=text, command=command,
            bg=SURFACE if primary else FIELD,
            fg=BUSY if primary else TEXT,
            activebackground=FIELD, activeforeground=TEXT,
            font=(FONT, SIZE_BODY), relief="solid", bd=1,
            highlightthickness=0, padx=10, pady=3,
            cursor="hand2")

    # -- body --------------------------------------------------------------
    def _build_body(self):
        body = tk.Frame(self.win, bg=SURFACE)
        body.pack(side="top", fill="both", expand=True, padx=PAD, pady=(10, PAD))
        body.columnconfigure(0, minsize=LABEL_COL)
        body.columnconfigure(1, weight=1)
        self.body = body
        self.row = 0

        self._section("INPUT")
        self._mic_row()
        self._gain_row()
        self._meter_panel()
        self._vad_row()

        self._section("RECOGNITION")
        self._model_row()

        self._section("HOTKEY")
        self._hotkey_row()

        self._section("BEHAVIOUR")
        self._checkboxes()

    def _section(self, title):
        lbl = tk.Label(self.body, text=title, bg=SURFACE, fg=BUSY,
                       font=(FONT, SIZE_HEAD, "bold"))
        lbl.grid(row=self.row, column=0, columnspan=2, sticky="w",
                 pady=(12, 4))
        self.row += 1

    def _label(self, text):
        tk.Label(self.body, text=text, bg=SURFACE, fg=TEXT,
                 font=(FONT, SIZE_BODY)).grid(row=self.row, column=0,
                                              sticky="w", pady=(0, ROW_GAP))

    def _help(self, text, bar_colour=None):
        holder = tk.Frame(self.body, bg=SURFACE)
        holder.grid(row=self.row, column=1, sticky="ew", pady=(0, ROW_GAP))
        if bar_colour:
            tk.Frame(holder, bg=bar_colour, width=3).pack(side="left",
                                                          fill="y", padx=(0, 8))
        tk.Label(holder, text=text, bg=SURFACE, fg=MUTED, justify="left",
                 wraplength=300, font=(FONT, SIZE_HELP)).pack(side="left")
        self.row += 1

    # -- controls ----------------------------------------------------------
    def _mic_row(self):
        self._label("Microphone")
        self.mic_names, self.mic_ids = self._input_devices()
        self.mic_var = tk.StringVar()
        cur = self.cfg.get("mic")
        self.mic_var.set(self.mic_names[self.mic_ids.index(cur)]
                         if cur in self.mic_ids else self.mic_names[0])
        box = ttk.Combobox(self.body, textvariable=self.mic_var,
                           values=self.mic_names, state="readonly",
                           font=(FONT, SIZE_BODY))
        box.grid(row=self.row, column=1, sticky="ew", pady=(0, ROW_GAP))
        box.bind("<<ComboboxSelected>>", lambda _e: self._restart_meter())
        self.row += 1

    def _slider(self, var, lo, hi, fmt):
        holder = tk.Frame(self.body, bg=SURFACE)
        holder.grid(row=self.row, column=1, sticky="w", pady=(0, ROW_GAP))
        readout = tk.Label(holder, bg=SURFACE, fg=MUTED, width=6, anchor="w",
                           font=(FONT_MONO, SIZE_HELP))
        scale = ttk.Scale(holder, from_=lo, to=hi, variable=var, length=248,
                          style="VF.Horizontal.TScale",
                          command=lambda _v: readout.configure(
                              text=fmt.format(var.get())))
        scale.pack(side="left")
        readout.pack(side="left", padx=(10, 0))
        readout.configure(text=fmt.format(var.get()))
        self.row += 1

    def _gain_row(self):
        self._label("Input boost")
        self.gain_var = tk.DoubleVar(value=float(self.cfg.get("gain", 1.0)))
        self._slider(self.gain_var, 1.0, 12.0, "{:.1f}x")

    def _vad_row(self):
        self._label("Voice sensitivity")
        self.vad_var = tk.DoubleVar(value=float(self.cfg.get("vad_threshold", 0.5)))
        self._slider(self.vad_var, 0.05, 0.9, "{:.2f}")
        self._help(HELP_VAD)

    def _model_row(self):
        self._label("Model")
        self.model_var = tk.StringVar(value=self.cfg.get("model", "turbo"))
        ttk.Combobox(self.body, textvariable=self.model_var, values=MODELS,
                     state="readonly", font=(FONT, SIZE_BODY)).grid(
            row=self.row, column=1, sticky="ew", pady=(0, ROW_GAP))
        self.row += 1
        self._help(HELP_MODEL)

    def _hotkey_row(self):
        self._label("Shortcut")
        self.hotkey_var = tk.StringVar(
            value=self.cfg.get("hotkey", "<ctrl>+`"))
        holder = tk.Frame(self.body, bg=SURFACE)
        holder.grid(row=self.row, column=1, sticky="w", pady=(0, ROW_GAP))
        self.hotkey_btn = tk.Button(
            holder, textvariable=self.hotkey_var, command=self.start_capture,
            bg=FIELD, fg=TEXT, activebackground=FIELD, activeforeground=TEXT,
            font=(FONT_MONO, SIZE_BODY), relief="solid", bd=1,
            highlightthickness=0, width=22, pady=3, cursor="hand2")
        self.hotkey_btn.pack(side="left")
        tk.Label(holder, text="click, then press", bg=SURFACE, fg=MUTED,
                 font=(FONT, SIZE_HELP)).pack(side="left", padx=(10, 0))
        self.row += 1
        self.hotkey_warn = None
        self._help(HELP_HOTKEY, bar_colour=WARN)

    def _checkboxes(self):
        self.clean_var = tk.BooleanVar(value=bool(self.cfg.get("cleanup", True)))
        self.always_var = tk.BooleanVar(value=bool(self.cfg.get("widget_always", False)))
        self.follow_var = tk.BooleanVar(value=bool(self.cfg.get("widget_follow", True)))
        self.sounds_var = tk.BooleanVar(value=bool(self.cfg.get("sounds", True)))
        self.multi_var = tk.BooleanVar(value=bool(self.cfg.get("multiline", False)))
        self.auto_var = tk.BooleanVar(value=self._autostart_installed())

        for text, var in (
            ("Remove filler words (um, uh, stutters)", self.clean_var),
            ("Always show the puck on screen", self.always_var),
            ("Follow the active window", self.follow_var),
            ("Play sounds", self.sounds_var),
            ("Keep line breaks in dictated text", self.multi_var),
            ("Start Puck at login", self.auto_var),
        ):
            tk.Checkbutton(
                self.body, text=text, variable=var, bg=SURFACE, fg=TEXT,
                selectcolor=FIELD, activebackground=SURFACE,
                activeforeground=TEXT, font=(FONT, SIZE_BODY),
                highlightthickness=0, bd=0, anchor="w",
            ).grid(row=self.row, column=0, columnspan=2, sticky="w", pady=1)
            self.row += 1

    # -- live meter --------------------------------------------------------
    def _meter_panel(self):
        panel = tk.Frame(self.body, bg=BG, highlightbackground=EDGE,
                         highlightthickness=1)
        panel.grid(row=self.row, column=0, columnspan=2, sticky="ew",
                   pady=(2, ROW_GAP))
        self.row += 1

        head = tk.Frame(panel, bg=BG)
        head.pack(fill="x", padx=12, pady=(8, 5))
        tk.Label(head, text="LIVE INPUT", bg=BG, fg=MUTED,
                 font=(FONT, SIZE_HELP, "bold")).pack(side="left")
        self.rms_label = tk.Label(head, text=f"rms 0.000 · target {METER_TARGET:.3f}",
                                  bg=BG, fg=MUTED, font=(FONT_MONO, SIZE_HELP))
        self.rms_label.pack(side="right")

        width = SEGMENTS * (SEG_W + SEG_GAP)
        self.meter = tk.Canvas(panel, width=width, height=SEG_H, bg=BG,
                               highlightthickness=0)
        self.meter.pack(padx=12, anchor="w")
        self.segments = []
        for i in range(SEGMENTS):
            x = i * (SEG_W + SEG_GAP)
            self.segments.append(
                self.meter.create_rectangle(x, 0, x + SEG_W, SEG_H,
                                            fill=EDGE, outline=""))
        # Marker segment sits at the target level; the last two are the clip zone.
        self.target_index = round(min(1.0, METER_TARGET / METER_FULL) * SEGMENTS) - 1

        tk.Label(panel, text=HELP_METER, bg=BG, fg=MUTED, justify="left",
                 wraplength=380, font=(FONT, SIZE_HELP)).pack(
            padx=12, pady=(5, 8), anchor="w")

    def _paint_meter(self, rms):
        lit = round(min(1.0, rms / METER_FULL) * SEGMENTS)
        for i, seg in enumerate(self.segments):
            if i >= SEGMENTS - 2:
                colour = LIVE if i < lit else EDGE
            elif i == self.target_index:
                colour = WARN
            else:
                colour = GOOD if i < lit else EDGE
            self.meter.itemconfig(seg, fill=colour)
        self.rms_label.configure(
            text=f"rms {rms:.3f} · target {METER_TARGET:.3f}")

    def _start_meter(self):
        try:
            import sounddevice as sd
        except Exception:
            return
        idx = self.mic_ids[self.mic_names.index(self.mic_var.get())]

        def cb(indata, frames, time_info, status):
            # Audio thread: touch the queue only, never a widget.
            self.rms_q.put(vfcore.rms(indata[:, 0]))

        try:
            kwargs = dict(samplerate=vfcore.SAMPLE_RATE, channels=1,
                          dtype="float32", callback=cb, blocksize=1024)
            if idx is not None:
                kwargs["device"] = int(idx)
            self.stream = sd.InputStream(**kwargs)
            self.stream.start()
        except Exception as exc:
            vfcore.log(f"settings meter unavailable: {exc}")
            self.stream = None
        self._poll_meter()

    def _poll_meter(self):
        latest = None
        try:
            while True:
                latest = self.rms_q.get_nowait()
        except queue.Empty:
            pass
        if latest is not None:
            self._paint_meter(latest)
        self._poll_job = self.win.after(50, self._poll_meter)

    def _stop_meter(self):
        if self._poll_job:
            try:
                self.win.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None
        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def _restart_meter(self):
        self._stop_meter()
        self._start_meter()

    # -- hotkey hooks ------------------------------------------------------
    def on_capture_state(self, active):
        self.hotkey_btn.configure(
            highlightbackground=BUSY if active else EDGE,
            fg=BUSY if active else TEXT)

    def on_hotkey_captured(self, combo):
        warning = vfhotkey.risky(combo)
        if warning and self.hotkey_warn is None:
            vfcore.log(f"hotkey {combo}: {warning[0]}")

    # -- helpers -----------------------------------------------------------
    def _centre(self):
        w, h = self.win.winfo_width(), self.win.winfo_height()
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        self.win.geometry(f"+{(sw - w) // 2}+{max(20, (sh - h) // 3)}")

    def _input_devices(self):
        names, ids = ["System default"], [None]
        try:
            import sounddevice as sd
            for i, d in enumerate(sd.query_devices()):
                if d["max_input_channels"] > 0:
                    names.append(f"[{i}] {d['name'].strip()[:38]}")
                    ids.append(i)
        except Exception:
            pass
        return names, ids

    def _autostart_installed(self):
        startup = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"
        return (startup / "Puck.lnk").exists()

    def _apply_autostart(self, enable):
        startup = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"
        link = startup / "Puck.lnk"
        if not enable:
            if link.exists():
                link.unlink()
            return
        try:
            import win32com.client
            shell = win32com.client.Dispatch("WScript.Shell")
            sc = shell.CreateShortCut(str(link))
            sc.TargetPath = str(vfcore.HERE / ".venv/Scripts/pythonw.exe")
            sc.Arguments = f'"{vfcore.HERE / "puck.py"}"'
            sc.WorkingDirectory = str(vfcore.HERE)
            sc.WindowStyle = 7
            sc.Save()
        except Exception as exc:
            vfcore.log(f"autostart shortcut failed: {exc}")

    def _launch(self, script):
        os.startfile(str(vfcore.HERE / script))

    def close(self):
        self._stop_meter()
        self.win.destroy()

    # -- save --------------------------------------------------------------
    def _save(self):
        cfg = vfcore.load_config()
        cfg["mic"] = self.mic_ids[self.mic_names.index(self.mic_var.get())]
        cfg["mic_name"] = vfcore.device_name(cfg["mic"])
        cfg["gain"] = round(float(self.gain_var.get()), 2)
        cfg["vad_threshold"] = round(float(self.vad_var.get()), 2)
        cfg["model"] = self.model_var.get()
        hk = self.hotkey_var.get()
        if hk and vfhotkey.valid(hk):
            cfg["hotkey"] = hk
        cfg["cleanup"] = bool(self.clean_var.get())
        cfg["widget_always"] = bool(self.always_var.get())
        cfg["widget_follow"] = bool(self.follow_var.get())
        cfg["sounds"] = bool(self.sounds_var.get())
        cfg["multiline"] = bool(self.multi_var.get())
        vfcore.save_config(cfg)
        self._apply_autostart(bool(self.auto_var.get()))
        vfcore.log(f"settings saved: hotkey={cfg['hotkey']} mic={cfg['mic']} "
                   f"gain={cfg['gain']} model={cfg['model']}")
        self._stop_meter()
        self.win.destroy()
        if self.on_save:
            self.on_save()


if __name__ == "__main__":
    # On macOS the puck is a native NSPanel, and Tk cannot share the process's
    # NSApplication with it - so Settings is launched as its own process.
    import tkinter as _tk
    _root = _tk.Tk()
    _root.withdraw()
    SettingsWindow(_root, vfcore.load_config(),
                   on_save=lambda: _root.after(200, _root.destroy))
    _root.mainloop()
