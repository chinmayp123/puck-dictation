"""The living mark, drawn with Pillow.

One drawing, three sizes: the app icon, the tray glyph and the puck's meter all
come from here, so they cannot drift apart.

It is drawn in a 256-unit box and downsampled with LANCZOS. That matters more
than it sounds - Tk's canvas has no anti-aliasing, so drawing this with canvas
primitives at 28px produces visibly jagged edges. Rendering big and shrinking
is what makes it look like an icon rather than a diagram.
"""
from PIL import Image, ImageDraw

BOX = 256

CAPSULE = (90, 22, 166, 150)
CAPSULE_R = 38
ARC = (54, 52, 202, 200)
ARC_STROKE = 18
STEM = (116, 196, 140, 216)
BASE = (86, 212, 170, 232)

# Slot rows per rung. Fewer slots as the glyph shrinks, so it never becomes a
# striped smudge; the three-slot rung is also what the puck uses at 28px.
ROWS = {
    4: (46, 70, 94, 118),
    3: (52, 86, 120),
    2: (70, 94),
}
SLOT_H = {4: 12, 3: 14, 2: 14}
SLOT_MIN, SLOT_MAX = 16, 52
CENTRE_X = 128

# Still frame per phase, longest-first per row.
PHASE_SLOTS = {
    "idle": (24, 20, 24, 18),
    "recording": (44, 30, 50, 34),
    "transcribing": (52, 40, 28, 18),
    "done": (52, 52, 52, 52),
    "error": (0, 14, 0, 0),
}


# What Windows asks a .ico for. Every entry is drawn at its own size rather
# than downscaled from the 256, because the whole point of the ladder below is
# that the glyph is a different drawing when it is small.
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)

# Windows 11 draws app icons as a rounded square at roughly this fraction of
# the box. The mark itself stays a capsule; this is the ground it sits on.
GROUND_RADIUS = 0.22

# A deck key's screen. The Ulanzi D200's LCD keys are 196px square; drawn at
# that size the glyph takes the rung it will actually be seen at, instead of
# a 512px drawing the key editor shrinks past the ladder's breakpoints.
KEY_SIZE = 196


def slot_count(size):
    """The size ladder: a filled mic reads at 16px, a striped one does not."""
    if size >= 128:
        return 4
    if size >= 24:
        return 3 if size >= 48 else 2
    return 0


def stroke_for(size):
    return 16 if size >= 48 else 20


def render(ink, size, slots=None, phase="idle", background=None, rungs=None):
    """Draw the mark in a single ink - never a gradient, never two-tone.

    `slots` overrides the phase's still lengths, in 256-box units, and is how
    the puck animates. `background` produces an opaque image, which avoids
    relying on Tk compositing RGBA over other canvas items.
    """
    mode, fill = ("RGB", background) if background else ("RGBA", (0, 0, 0, 0))
    img = Image.new(mode, (BOX, BOX), fill)
    d = ImageDraw.Draw(img)

    n = rungs if rungs is not None else slot_count(size)
    stroke = stroke_for(size)

    if n == 0:
        d.rounded_rectangle(list(CAPSULE), radius=CAPSULE_R, fill=ink)
    else:
        d.rounded_rectangle(list(CAPSULE), radius=CAPSULE_R, outline=ink, width=stroke)
        rows = ROWS[n]
        height = SLOT_H[n]
        lengths = list(slots) if slots is not None else list(
            PHASE_SLOTS.get(phase, PHASE_SLOTS["idle"]))
        if slots is None and len(lengths) > n:
            keep = {3: (0, 1, 2), 2: (1, 2)}[n]
            lengths = [lengths[i] for i in keep]
        for y, length in zip(rows, lengths):
            length = max(0.0, min(float(SLOT_MAX), float(length)))
            if length < SLOT_MIN:
                continue
            half = length / 2.0
            d.rounded_rectangle(
                [CENTRE_X - half, y, CENTRE_X + half, y + height],
                radius=height / 2.0, fill=ink)

    d.arc(list(ARC), start=0, end=180, fill=ink, width=ARC_STROKE)
    d.rounded_rectangle(list(STEM), radius=10, fill=ink)
    d.rounded_rectangle(list(BASE), radius=10, fill=ink)
    return img.resize((size, size), Image.LANCZOS)


def icon(size, ink, ground):
    """The mark on an opaque rounded ground, for a Windows shortcut.

    The tray glyph is transparent because it sits on a taskbar whose colour
    Windows chooses. A shortcut icon has no such backing: TEXT ink alone is
    invisible against a light Explorer window, which is the whole reason this
    exists rather than reusing render() directly.
    """
    # Draw the ground oversized and shrink it, for the same reason the mark is
    # drawn in a 256-box: Pillow does not anti-alias a rounded rectangle.
    big = size * 4
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle(
        [0, 0, big - 1, big - 1], radius=int(big * GROUND_RADIUS), fill=ground)
    img = img.resize((size, size), Image.LANCZOS)
    img.alpha_composite(render(ink, size))
    return img


def write_ico(path, ink, ground, sizes=ICON_SIZES):
    """Write a multi-size .ico. Returns the path.

    Pillow's `sizes=` argument would resample one image down to each entry,
    which is exactly what the ladder exists to prevent - a 4-rung glyph
    squeezed to 16px is the striped smudge slot_count() avoids. Passing the
    separately drawn images as `append_images` keeps each rung.
    """
    imgs = [icon(s, ink, ground) for s in sorted(sizes)]
    imgs[-1].save(str(path), format="ICO", append_images=imgs[:-1],
                  sizes=[(s, s) for s in sorted(sizes)])
    return path


def write_png(path, ink, ground, size=KEY_SIZE):
    """Write one square PNG, for a key editor or anything else that wants a
    single image rather than an .ico. Returns the path.

    Drawn at `size`, not resampled from a larger one, for the same reason
    write_ico() draws every entry: the rung count belongs to the size.
    """
    icon(size, ink, ground).save(str(path), format="PNG")
    return path


if __name__ == "__main__":
    # `python vfmark.py <path> [size]` - how setup.ps1 gets icons without an
    # asset in the repo. The extension picks the format: .ico writes every
    # size Windows asks for, .png writes one image at `size`. vftheme is
    # imported here rather than at module scope so the drawing itself stays
    # free of the palette.
    import sys

    import vftheme

    out = sys.argv[1] if len(sys.argv) > 1 else "puck.ico"
    ink, ground = vftheme.rgb(vftheme.TEXT), vftheme.rgb(vftheme.BG)
    if out.lower().endswith(".png"):
        size = int(sys.argv[2]) if len(sys.argv) > 2 else KEY_SIZE
        print(write_png(out, ink, ground, size))
    else:
        print(write_ico(out, ink, ground))
