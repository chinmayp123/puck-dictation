# Puck — UI design reference

Written for an agent making visual changes to this app. It documents what
exists today, the constraints that break things silently when ignored, and
recipes for the most likely changes.

Everything is Tkinter on Windows. No web view, no CSS, no component framework.
The puck is manual pixel coordinates on a `Canvas`; windows are `tk`/`ttk` with
`grid()` and `pack()`; the tray glyph is drawn with Pillow.

---

## 1. The surfaces

| Surface | File | What it is |
|---|---|---|
| **Tokens** | `vftheme.py` | Every colour and font. The only file with hex literals |
| **Puck** | `vfwidget.py` | Borderless always-on-top status overlay |
| **Settings** | `vfsettings.py` | 460×770 window, from the tray or the puck menu |
| **Onboarding** | `vfonboard.py` | 520×470 first-run wizard, three steps |
| **Tray + logo** | `vftray.py` | Notification icon and the procedural mark |
| **Hotkey capture** | `vfhotkey.py` | Shared by settings and onboarding |

`puck.py` `main()` wires them together and owns the `actions` dict both
menus dispatch through.

---

## 2. Hard constraints

Each of these was an actual defect, not a hypothetical.

**The puck must never take focus.** `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` is
applied in `Widget._noactivate()`. Dictated text is pasted with Ctrl+V into
whatever window has focus — if the puck can be activated, the paste lands in
the puck and the user's text vanishes. Any new window shown during recording
needs the same treatment.

**The daemon does restore focus, and that is not a contradiction.**
`Engine.start()` records the foreground window when dictation begins;
`vfcore.paste()` returns focus there before pasting, so clicking into another
app mid-sentence does not deliver your text to it.

**Never call `lift()` on the puck.** It is already `-topmost`; re-raising
churns z-order and makes terminal UIs redraw and stutter.

**`TRANSPARENT = "#010101"` is a keying colour.** Registered with
`-transparentcolor`, so those pixels are see-through *and* click-through.
Never render it, never let a palette value drift onto it.

**Tkinter owns the main thread.** Audio callbacks, transcription, the hotkey
listener and the tray all run elsewhere and must never touch a widget. They
`post()` to a queue drained by `_tick()` every 33 ms (puck) or an `after(50)`
loop (settings meter, onboarding).

**No blur, no drop shadow, no per-pixel alpha.** Only whole-window `-alpha`.

**Corner radii are faked, and the naive version breaks.** The 12-point
smoothed rounded-rect degenerates into a squircle once the radius reaches half
the box — visible on the 44×44 idle puck. `_capsule_points()` samples real
corner arcs instead.

---

## 3. Tokens

`vftheme.py` is authoritative. **No other module may contain a hex literal.**

    grep -n '#[0-9a-fA-F]\{6\}' vfwidget.py vfsettings.py vftray.py vfonboard.py

should match nothing.

Surfaces `BG` (darkest — puck body, inset panels), `SURFACE` (window grounds),
`FIELD` (inputs, buttons), `EDGE` (1px outlines, tracks, unlit segments).
Text `TEXT`, `MUTED`, `DIM`. State `LIVE` (red, mic open or error), `BUSY`
(blue, transcribing *and* the interactive accent), `GOOD` (green), `WARN`
(amber, clipping and risky hotkeys), `CMD` (violet, instruct mode).

There is deliberately **no `ACCENT`** — settings once called blue "ACCENT"
while the puck called red "ACCENT", which is what caused the drift.

Type: `Segoe UI`, with `Consolas` for timers, RMS readouts and hotkey tokens.

---

## 4. The puck

Constant **height 44**, radius 22, width per state:

| State | Width | Slots | Label | Extras |
|---|---|---|---|---|
| `idle` | 46 | `DIM`, still | — | hidden unless `widget_always` |
| `recording` | card, 440 | `LIVE`, level-driven | "Listening" | `M:SS` timer; transcript below |
| `transcribing` | 160 | `BUSY`, cycling | "Transcribing" | — |
| `done` | 276 | `GOOD`, all full | 30 chars of pasted text | click undoes the paste |
| `error` | 164 | `LIVE`, one stub | "No speech" etc. | clears itself after 1.5s |

Recording is drawn as a card (440 wide) from the press: a muted ellipsis
until the first preview settles, then the wrapped live transcript. It is the
one shape taller than 44: it grows to fit its lines, is not in `WIDTHS` so it
does not inflate `MAX_W`, and grows upward under a bottom anchor. Its
`WIDTHS` entries (`recording`, `recording_target`, `partial`) are the
capsule it falls back to when a drag-to-cancel is armed, and `partial` is
what sets `MAX_W`.

Plus five layout variants that are not states: `recording_target` (276, when
the target window is named), `partial` (328, live transcript), `cancel` (198,
armed to discard), `instructing` (184, `CMD` ink while rewriting) and
`error_wide` (276, below).

**Every label must be truncated to `LABEL_CHARS`.** The capsule does not grow
to fit its text, and anything past the right edge is clipped by the window with
no ellipsis to show it was cut — which is how "No audio from SteelSeries Sonar
- Microphone" reached the user as a fragment.

**`error_wide` is for messages that name something.** The narrow error pill
leaves 105px between `LABEL_X` and the timer inset, and the longest fixed
message ("Nothing captured") measures 103 — so it fits the vocabulary exactly
and nothing more. A message carrying a device name does not, so anything over
`ERROR_CHARS` takes the 276 variant and holds for 2.6s rather than 1.5s,
because there is more to read. Everything else stays narrow: widening the pill
for "No speech" would waste 112px of screen on nine characters.

**The puck reports attempts, not conditions.** Nothing here is sticky. A dead
microphone is discovered when the user reaches for it — `Engine._finish` checks
the peak against `vfcore.SILENT_PEAK` once a recording ends — and the message
fades like any other. Probing the device at startup to warn ahead of time was
tried and removed: it opened the microphone on every launch to raise something
the user had not gone looking for yet.

**The glyph is the logo mark itself**, drawn at 28px from the same 256-unit
geometry as the tray icon and app icon — the puck, the tray and the icon are
one instrument at three sizes, not three drawings of a microphone. Label at
`x=45`. Timer inset 14 from the right.

**The three grille slots are the level meter.** Rows at `y = 52/86/120` in the
256 box, length `16 + 36 * norm` where `norm = min(1, peak/0.12)`, each offset
by a sine so they breathe independently. Ink becomes `WARN` past `peak > 0.35`,
which is the one diagnosis the puck gives alone. In `transcribing` they ignore
audio and cycle in sequence, ~160 ms apart.

**Resizing anchors the left edge.** Never re-centre on resize, or a puck the
user placed crawls across the screen on every state change. `follow_foreground()`
reserves room for the widest state (268) so growth never runs off an edge.

**Placement:** follows the focused window by default, anchored to a corner
from `config.widget_anchor` (`top_right` default). Top anchors add
`TITLEBAR_OFFSET` (44) to clear title and tab bars. Prefer top anchors — the
bottom of a window is where input fields and prompts live. Dragging pins it.

**Fade:** whole-window alpha ramped in 6 steps from `_tick`, withdrawing only
at zero.

State machine:

```
idle ──hotkey──> recording ──release──> transcribing ──┬──> done  ──1100ms──> idle
                                                       └──> error ──1500ms──> idle
```

---

## 5. Settings

460×770, not resizable. Dark title strip (34 high), body with a 116-wide label
column, section headers in `BUSY` (`INPUT`, `RECOGNITION`, `HOTKEY`,
`BEHAVIOUR`), and a button bar pinned to the bottom.

**Live input meter:** 27 segments under the gain slider, lit count
`round(min(1, rms/0.16) * 27)`, `GOOD` when lit, an always-`WARN` marker at the
0.075 target, and the last two always `LIVE` as a clip zone. It opens its own
short-lived `InputStream`; the callback only touches a queue, drained by
`after(50)` on the main thread, and the stream closes on destroy. It shows the
**raw** level, before gain — gain and VAD still need a restart to reach the
running `Engine`.

**ttk gotcha:** clam ignores `fieldbackground` unless you also `map()` it for
the `readonly` state, or comboboxes render as washed-out light boxes.

---

## 6. Onboarding

520×470, three skippable steps, shown when `config.json` is absent. It wraps
existing logic — `mictest.py`'s probe sweep and verdict thresholds,
`calibrate.py`'s sentences and 12-config grid search — and writes the same
config keys.

The scoring pass **reuses the daemon's loaded model** via the `get_model`
callable rather than loading a second copy into VRAM; if it is not ready, the
step degrades to level-derived settings instead of blocking.

Step 3 encodes the hotkey lesson: capturing `Ctrl+<letter>` or anything with
`Alt+Space` raises a warning naming the actual key, beside a row of safe
choices. It warns, never blocks, and validates with `HotKey.parse()`.

---

## 7. The mark

A capsule outline whose four grille slots are the level meter. Drawn
procedurally in `vftray.mark()` at 256×256 and LANCZOS-downsampled — **no image
of the mark is committed to this repo.** `vfmark.py` is the only drawing of it.

The Windows shortcut needs a real file, so `python vfmark.py puck.ico` writes
one at install and `.gitignore` keeps it out. `python vfmark.py puck.png`
writes a single 196px square alongside it for deck key editors (Ulanzi Studio,
the Stream Deck app), which take a PNG rather than an .ico; pass a size as a
second argument for a different key. Two rules make that safe:

- **Every size in the `.ico` is drawn at that size**, not resampled down from
  the 256. Pillow's `sizes=` argument would resample, which is precisely the
  striped smudge the ladder below exists to prevent. `write_ico()` passes the
  separately drawn images as `append_images` instead.
- **The shortcut icon gets an opaque ground**, unlike the tray glyph. The tray
  sits on a taskbar whose colour Windows picks; a shortcut has no such backing,
  and `TEXT` ink alone vanishes against a light Explorer window. `icon()` puts
  the mark on a `BG` rounded square — the puck's own body colour, so the icon
  is the puck. It stays a single ink, and the ground is never a third colour.

Single ink throughout: never a gradient, never two-tone, never the slots in a
second colour.

| Phase | Ink | Slots |
|---|---|---|
| Idle | `MUTED` | short, still |
| Recording | `LIVE` | driven by level |
| Transcribing | `BUSY` | travelling |
| Done | `GOOD` | all four full |
| Error | `LIVE` | one stub, second row |

**Size ladder:** 256/128 → four slots, 64 → three, 32 → two, 16 → slots close
and the capsule goes solid. A filled mic reads at 16px; a striped smudge does not.

**The tray does not animate.** Redrawing at 256 and downsampling 30×/second for
a 16px glyph is indefensible. Each state takes its still frame, and every
animated state has a still that reads the same.

---

## 8. Change recipes

**Retheme** → `vftheme.py` only.

**Resize the puck** → `H` and `WIDTHS` in `vfwidget.py`. Ring, label and timer
follow automatically; re-check the 30-char truncation.

**Re-anchor the puck** → `ANCHORS` / `follow_foreground()`. Never hardcode a
position; respect `widget_anchor` and the follow/pinned split.

**Add a puck state** → a branch in `_apply()`, an entry in `WIDTHS`, a post
from `Engine`, and a `_tick` branch if the ring should differ.

**Add a setting** → the control in `vfsettings`, the key in `vfcore.DEFAULTS`,
and read it back in `_save()`. Anything absent from `DEFAULTS` is silently
dropped by `save_config()`.

**Add a menu item** → both `Widget._build_menu()` and `Tray._menu()`, plus a
handler in `actions` in `puck.py`.

**Change hotkey capture** → `vfhotkey.py` only. Both windows use the mixin; do
not write a second implementation.

---

## 9. Pitfalls

**Hotkey choice is not cosmetic.** `Ctrl+<letter>` is a control character —
`Ctrl+J` is a newline and types into consoles. Anything with `Alt+Space` opens
the Windows window menu, and auto-repeat while held makes terminals flicker.
Punctuation, function keys and `` Ctrl+` `` are safe.

**Punctuation keys report `char=None` while a modifier is held** and must be
resolved by virtual-key code — `OEM_VK` in `puck.py`, `SPECIAL` in
`vfhotkey.py`.

**Never synthesize modifier key-ups blindly.** A lone `Alt` keyup activates a
window's menu bar. `vfcore.paste()` checks `GetAsyncKeyState` first.

**Verify visually, and clean up.** Build the surface under a throwaway `Tk()`
root, drive it through its states from a thread, screenshot, destroy. Every
defect in this file's history was caught that way and none by compiling.

**The daemon runs hidden under `pythonw`.** No console; `vfcore.log()` writes
`puck.log`. Use `puck-restart` and `puck-log`.

---

## 10. The six extra behaviours

All built. Notes where the implementation diverged from the handoff:

- **Paste target** — the puck names the window the text will land in, in the
  card's header. Titles are trimmed to their distinctive part.
- **Slide to cancel** — dragging while live arms a discard past
  `CANCEL_TRAVEL`; the ring turns `WARN` and the timer hides. A discard must
  not persist the dragged position.
- **Recent dictations** — last five, in-memory only. The menu is rebuilt on
  each right-click so the list is current.
- **Undo** — triggered by *clicking* the puck, not by the hotkey as specced:
  the hotkey window overlaps normal use, so a second dictation within five
  seconds would undo the first instead of recording.
- **Live partial transcript** — shares the engine's single model behind
  `model_lock` and skips its turn if the final pass holds it, rather than
  taking a second model handle. Greedy and no VAD, but it does get the
  vocabulary prompt: people read this while speaking, and "re base" for
  "rebase" is exactly what they notice.

  **It must never rewrite itself.** Each pass re-decodes the whole clip from
  scratch, and the clip stops mid-sentence, so Whisper invents an ending that
  the next pass replaces. Posting that raw is legible-looking churn: the reader
  is composing their next sentence off text that keeps changing underneath
  them. `vfcore.settle_preview()` posts only what two consecutive passes agree
  on, compared loosely enough that case and trailing punctuation are not
  disagreements, and the result never shrinks. The cost is that the preview
  trails the newest pass by its unconfirmed tail, and nothing appears until the
  second pass. That is the right trade — the text is a reading aid, and a
  wrong word held for one second is worse than a right word arriving one
  second later. It never reaches the clipboard; the final pass does that.
- **Instruct mode** — `CMD` ink, off by default. The rewrite backend is not
  local; see `vfinstruct.py`. The prompt goes on **stdin**, because `claude`
  resolves to a `.cmd` shim and cmd.exe truncates an argv string at its first
  newline.
