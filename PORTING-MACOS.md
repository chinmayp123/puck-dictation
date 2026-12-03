# Porting Puck to macOS

Scope of the Windows coupling, the three risky parts resolved on paper, and a
sequenced plan. No *port* code has been written; `macbench.py` is the step-0
measurement, and section 4 now records what it found. Line numbers are against
`077ab58`.

The app was called VoiceFlow when this was written, and the `file:line`
references below are left as they were at `077ab58` — `voiceflow.py` is now
`puck.py`, `voicectl.ps1` is now `puckctl.ps1`, and `vfpuck.py` is now
`vfpanel.py`. Rewriting those citations would make the document lie about the
code it actually measured.

The app does not run on macOS today. It is not a config flag: 39 call sites
across 7 files bind it to Win32, and one of them — the non-activating puck —
is load-bearing for the app's central promise (text lands in the window you
started in, not in the puck).

## 1. The inventory

Every platform-specific call site, grouped by what it actually does.

### A. Focus and window identity — the hard group

| Site | Does | macOS equivalent |
|---|---|---|
| `vfcore.py:203-215` `foreground_window()` | `(hwnd, title)` of focused window | `NSWorkspace.frontmostApplication()` to pid + localizedName |
| `vfcore.py:218-239` `focus_window(hwnd)` | Re-focus a window, via `AttachThreadInput` | `NSRunningApplication.activateWithOptions_` |
| `vfwidget.py:90-104` `_foreground_rect()` | Screen rect of focused window, so the puck can follow it | Accessibility API: `AXUIElementCopyAttributeValue(kAXFocusedWindow)` to `kAXPosition` / `kAXSize` |
| `vfwidget.py:107-109` `_virtual_screen()` | Multi-monitor bounding box | `NSScreen.screens()` union of `frame` |

**The token problem.** `hwnd` is an opaque integer passed through 42 sites
(`vfcore.py` x24, `voiceflow.py` x10, `vfwidget.py` x8), stored on the engine
across the record to transcribe to paste lifecycle. macOS has no single
equivalent: the app is a **pid**, the window is an **AXUIElement**. The platform
layer must return an opaque token both backends mint and consume, and the
parameter name `target_hwnd` has to go. This is the widest-reaching mechanical
change in the port and it touches the tests.

**The granularity loss.** Windows re-focuses a *window*. macOS activation is
per-*application*. Dictating into one VS Code window and having the text land
in a different VS Code window is a real regression. The Accessibility API can
raise a specific window (`kAXRaiseAction`), so this is recoverable — but only
with the same permission the puck already needs.

### B. Modifier polling

`vfcore.py:265-272`, `vfcore.py:302-309`, `vfcore.py:349-356`, `voiceflow.py:385`

`GetAsyncKeyState(vk) & 0x8000` — physical key state, four sites. Three of them
guard the same subtle bug, documented at `vfcore.py:345-348`: releasing a
modifier that was never pressed makes Windows open the menu bar and terminals
flicker, so only physically-held modifiers get a synthetic keyup.

macOS: `Quartz.CGEventSourceKeyState(kCGEventSourceStateHIDSystemState, keycode)`.
Direct equivalent, different keycodes. The bug being guarded is Windows-specific,
but the guard is harmless to keep and cheap to port.

`voiceflow.py:385` is separate: it reads Shift at hotkey-press time to decide
instruct mode. Same call, must not be dropped — `tests.py` pins instruct-mode
behaviour.

### C. Synthetic keystrokes

`vfcore.py` sends Ctrl+C (read selection), Ctrl+V (paste), Ctrl+Z (undo) via
pynput. On macOS these become Cmd+C/V/Z. Mechanically trivial — `Key.ctrl` to
`Key.cmd` behind a platform constant.

The clipboard save/restore dance around them (`vfcore.py:316-345`) and the
sentinel trick that stops a stale clipboard reading as a selection
(`vfcore.py:242-288`) are platform-neutral and carry over unchanged.

### D. Puck window styling — the load-bearing group

| Site | Does |
|---|---|
| `vfwidget.py:271-278` `_noactivate()` | `WS_EX_NOACTIVATE` + `WS_EX_TOOLWINDOW` |
| `vfwidget.py:171-173` | `-transparentcolor #010101` chroma key |

See section 2. Both are resolved by the same decision.

### E. Tray

`vftray.py:22-26` reads `GetSystemMetrics(49)` for the shell's icon size, so the
procedural glyph is rendered at the exact size it will be drawn — the size
ladder in `vfmark.py` exists so it does not mush at 16px. The macOS menubar is a
fixed 22pt (44px @2x), so this becomes a constant.

`vftray.py:103` runs pystray on a background thread. See section 2 — this is the
structural conflict.

### F. Launchers, autostart, shell-outs

- 11 `.cmd` files plus `voicectl.ps1` become shell scripts
- `vfsettings.py:396-417` Startup-folder `.lnk` via `win32com` becomes a launchd
  plist in `~/Library/LaunchAgents`
- `os.startfile` x4 (`vfsettings.py:420`, `voiceflow.py:587,588,596`) becomes `open`
- `voiceflow.py:513` shells to `voicectl.ps1` for status
- `vfinstruct.py:57` notes `claude` resolves to a `.cmd` shim, which is why the
  prompt goes on stdin — on macOS it is a plain binary, and the stdin choice is
  still correct (`tests.py` pins it)

All routine. Volume, not difficulty.

### G. Sound

`voiceflow.py:28,54` — `winsound.Beep(freq, dur)` on a daemon thread. macOS has
no tone generator; use `NSSound` with short generated WAVs, or `afplay`. Small.

### H. CUDA

`vfcore.py:91-108` `register_cuda_dlls()` uses `os.add_dll_directory`, which does
not exist on macOS. It is already wrapped in `except (OSError, AttributeError)`,
so it degrades quietly.

`voiceflow.py:85-92` already ladders `cuda/float16` to `cpu/int8`. **The model
loads and runs on macOS as-is**, on CPU. See section 4 for whether that is fast
enough.

## 2. The three risky parts, resolved

All three are the same question: **who owns `NSApplication`?**

### Risk 1 — the puck must never take focus

On Windows `WS_EX_NOACTIVATE` guarantees it. Two things depend on that
guarantee, and only one is obvious.

1. **The paste target.** If the puck can take focus, the paste lands in the puck.
2. **The follow loop.** `_foreground_rect()` reads `GetForegroundWindow()` while
   the puck is visible. The comment at `vfwidget.py:92-95` spells out why that is
   safe: the puck can never report *itself* as foreground. Without the guarantee
   the puck follows itself — a runaway feedback loop, not a cosmetic glitch.

**Resolution.** `NSPanel` with `NSWindowStyleMaskNonactivatingPanel` at
`NSFloatingWindowLevel` is an exact equivalent. There is no tkinter equivalent.

If the puck stays tkinter, both dependencies need explicit replacements: (1) is
survivable because `vfcore.paste()` already re-focuses the origin before pasting
(`vfcore.py:328-337`) — the recovery path exists, it just goes from a rarely-hit
fallback to the normal case, costing a visible flicker and roughly 100ms on
every paste; (2) needs an explicit self-PID check in the follow loop instead of
an implicit guarantee. Both are patchable. Neither is as good.

### Risk 2 — tkinter and the menubar both want the main thread

`DESIGN.md:51` states the rule: **tkinter owns the main thread**, and
`voiceflow.py:652` ends in `widget.run()`. `vftray.py:103` puts pystray on a
background thread, which is fine on Windows.

On macOS both Tk-Aqua and pystray's darwin backend drive `NSApplication`, and
`NSApplication` must be on the main thread. They cannot coexist in one process.

**Resolution — and the finding that makes this cheap.** The puck's right-click
menu is a *superset* of the tray menu. Comparing `vftray.py:68-84` against
`vfwidget.py:_build_menu`, the puck has every tray item plus a Position cascade
and Paste recent. Dropping the menubar icon on macOS costs exactly three things:

- the state-carrying glyph (grey / red / blue / green)
- the status header line
- "Open log folder"

Nothing functional. Set `widget_always: true` as the macOS default so there is
always a puck to right-click, and the tray can be skipped entirely for a first
working build.

### Risk 3 — transparent background

`-transparentcolor` is Windows-only. It is already inside `try/except
tk.TclError` (`vfwidget.py:171-173`), so macOS degrades to a visible `#010101`
rectangle behind the capsule rather than crashing. Tk-Aqua's `-transparent` is
the nearest thing and is known to be finicky; an `NSWindow` with a clear
background is trivial.

**The pattern:** all three risks dissolve if the puck is a pyobjc `NSPanel`, and
all three need separate workarounds if it stays tkinter.

## 3. Two architectures

### A — tkinter puck, no menubar icon

Keep `vfwidget.py` on tkinter. Add a `vfplatform.py` seam for groups A-C, F, G.
Skip the tray on macOS. Settings and onboarding work unchanged — they are
ordinary Tk windows.

- **Wins:** one shared `vfwidget.py`; both platforms exercise the same UI code;
  smallest diff; testable on your Mac soonest.
- **Costs:** focus flicker and added latency on every paste; explicit self-PID
  guard in the follow loop; no transparency without fighting Tk-Aqua; no menubar.
- **Verdict:** the fastest path to *does it dictate at all*, which is the
  question actually worth answering first.

### B — pyobjc-native shell

Rewrite the puck as an `NSPanel` and the menubar as a native `NSStatusItem`, one
`NSApplication` owning both. `vfsettings.py` and `vfonboard.py` stay tkinter but
must launch as **separate processes** — `vfonboard.py` currently takes the puck's
Tk root as its parent (`voiceflow.py:641`), so that coupling has to be cut.

- **Wins:** exact `WS_EX_NOACTIVATE` parity, real transparency, real menubar with
  the state glyph, no focus flicker.
- **Costs:** `vfwidget.py` is roughly 630 lines of Tk canvas drawing to
  re-express in Core Graphics; the app forks into two UI stacks; `vfmark.py`'s
  Pillow rendering needs an `NSImage` path.
- **Verdict:** the correct end state, and far too much to commit to before
  knowing whether transcription is fast enough to be worth using.

**Recommendation: A first, B if you keep it.** A answers the question that
decides everything else — is CPU transcription on Apple Silicon fast enough that
anyone wants this? — for a fraction of B's cost. Every piece of A except the
puck internals is reused by B.

## 4. The unknown, measured — **step 0 is done**

`ctranslate2` has no Metal backend, so on Apple Silicon `large-v3-turbo` runs on
CPU via the existing `cpu/int8` fallback. The README promises text "in about half
a second". Measured with `macbench.py` on an **Apple M1, macOS 26.2, Python
3.14.2**, median of warm runs:

| clip | `faster-whisper` cpu/int8 | `mlx-whisper` Metal |
|---|---|---|
| 4.3s | 3.53s | **1.38s** |
| 12.3s | 3.99s | **1.69s** |

**CPU int8 does not hold the promise — it is ~2.4x over budget and the port is
not worth doing on it.** MLX is ~2.6x faster and lands at ~1.4–1.7s: roughly 3x
the Windows GPU build, but a usable dictation latency.

Transcription was correct on both backends at both lengths, so this is purely a
speed result. Model load is 28s cold (a ~1.6GB HuggingFace fetch), 2.4s warm;
that is startup, not per-dictation.

**Latency is nearly flat with clip length.** Three times the audio cost MLX 23%
more time, because Whisper pads every clip to a fixed 30s window. Two
consequences:

- The honest gate is **the wait**, not transcribe/duration. A ratio gate scores
  one backend differently purely by how long you spoke — the run above reads
  0.32x then 0.14x for the same MLX build. `macbench.py` gates on seconds per
  30s window for this reason.
- Long dictations are proportionally cheaper, so the *short* clip is the one to
  tune against.

**`mlx-whisper` needs `ffmpeg` only for file paths, not for arrays.** Its
`load_audio` shells out to `ffmpeg` when handed a path; passing a float32 numpy
array skips that entirely. Puck already holds sounddevice arrays, so the
swap adds no `ffmpeg` dependency — but a naive port that writes a temp WAV
would.

The swap is contained, because `voiceflow.py:85-92` is already an attempts
ladder. It is no longer an optional second workstream: it is a prerequisite.

## 5. Sequenced plan

Each step ends somewhere testable.

0. ~~**Measure CPU transcription speed.**~~ **Done** — see section 4. Verdict:
   continue, but not on `faster-whisper`.
0.5 ~~**Swap the backend to `mlx-whisper` on macOS.**~~ **Done** — `vfwhisper.py`.
   The ladder moved out of `Engine.load_model` into `vfwhisper.attempts()`,
   which puts MLX first on macOS and keeps `cpu/int8` under it. Backends now
   return text rather than `(segments, info)`, so the three call sites in
   `voiceflow.py` and the scoring pass in `vfonboard.py` speak one interface.
   Measured in the app's own path: **1.43s, down from 3.52s** on the 4.3s
   clip. Two things the swap had to absorb:
   - **MLX has no VAD.** `vad_filter=True` was doing real work — without it
     Whisper invents "Thank you." over dead air. `vfwhisper._speech_only()`
     runs the same Silero model faster-whisper ships and hands MLX only the
     speech. Verified: 3s of silence returns `''`, not a hallucination.
   - **MLX has no beam decoder.** Passing `beam_size` at all — even `1` —
     raises `NotImplementedError`, so it is dropped and greedy decoding with
     temperature fallback stands in. `beam_size` in config.json is therefore
     inert on macOS; the log says so once per run.
1. **Extract `vfplatform.py`.** Move groups A-C and G behind a backend interface;
   the Windows implementation moves in unchanged; `tests.py` still green on
   Windows. *No behaviour change — this is the safe, reviewable step.*
   **Update:** `tests.py` now runs on macOS — step 0.5 had to route `beep()`
   through `vfplatform` to import `voiceflow` at all, which took group G with
   it. 122 pass; 1 fails, and it is a real macOS gap rather than a port
   regression: `vfhotkey.py:29` offers `<scroll_lock>` as a SAFE_CHOICE and
   pynput's darwin backend has no `Key.scroll_lock`. That table needs
   replacing, not translating — see section 6.
2. **Replace the `hwnd` token.** Opaque token minted and consumed by the backend;
   retire the `target_hwnd` name across 42 sites; extend `tests.py` to pin that
   the token round-trips.
3. **Darwin backend for A-C and G.** NSWorkspace, Quartz key state, Cmd not Ctrl,
   afplay. Requires granting Accessibility and Input Monitoring to the Python
   binary — expect this to be the first thing that silently does nothing.
4. **Make the puck survive on Tk-Aqua.** Self-PID guard in the follow loop;
   `widget_always` default true on macOS; accept the opaque background.
5. **Launchers and autostart.** Shell scripts, launchd plist, `open`.
6. **First end-to-end dictation on the Mac.** Ship or stop here.
7. *(Optional, architecture B)* Native `NSPanel` puck and `NSStatusItem` menubar.

Steps 1 and 2 are pure refactors that improve the Windows codebase whether or not
the port ships. Step 0 can invalidate steps 3-7, which is why it is step 0.

## 6. Accepted losses on macOS

- Window-level focus restore degrades to app-level unless the Accessibility path
  in step 3 is done properly
- Dictation lands in ~1.4–1.7s rather than the ~0.5s the README promises, even
  on MLX (section 4). The README's timing claim needs qualifying per platform
- No `winsound` tone generation — pre-rendered cues instead
- Under architecture A: no menubar glyph, no transparency, visible focus flicker
  on paste
- `vfhotkey.py:46-60` `risky()` warns about `Alt+Space` and `Ctrl+<letter>`, both
  Windows-specific reasoning. macOS has its own set (`Cmd+Space` is Spotlight)
  and the table needs replacing, not translating.
