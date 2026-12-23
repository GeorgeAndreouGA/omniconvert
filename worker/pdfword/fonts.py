"""What a PDF font name says about the text: its family, and whether it is bold or italic."""

from __future__ import annotations

import re

from worker.pdfword.model import Font

# Faces that stand in for Office fonts in PDFs made on Linux (metric-compatible), and PostScript
# names of the Office fonts themselves. A converted document asks for the Office family, which
# every Office installation has.
_ALIASES = {
    "caladea": "Cambria",
    "carlito": "Calibri",
    "liberation serif": "Times New Roman",
    "liberation sans": "Arial",
    "liberation sans narrow": "Arial Narrow",
    "liberation mono": "Courier New",
    "tinos": "Times New Roman",
    "arimo": "Arial",
    "cousine": "Courier New",
    "tex gyre adventor": "Century Gothic",
    "helvetica": "Arial",
    "helvetica neue": "Arial",
    "nimbus sans": "Arial",
    "nimbus sans l": "Arial",
    "nimbus roman": "Times New Roman",
    "nimbus roman no9 l": "Times New Roman",
    "times": "Times New Roman",
    "times roman": "Times New Roman",
    "times new roman ps": "Times New Roman",
    "courier": "Courier New",
    "courier new ps": "Courier New",
    "arial ps": "Arial",
    "arial mt": "Arial",
    "dejavu sans": "DejaVu Sans",
    "deja vu sans": "DejaVu Sans",
    "deja vu serif": "DejaVu Serif",
    "deja vu sans mono": "DejaVu Sans Mono",
    "gfs didot": "GFS Didot",
    "symbol": "Symbol",
    "zapf dingbats": "Wingdings",
}
# Names a PDF writer makes up, which say nothing about the face.
_MEANINGLESS = re.compile(r"^(?:CIDFont\+F\d+|[FT]\d+(?:_\d+)?|TT[0-9A-F]+(?:o\d+)?|Type3|Untitled)$", re.IGNORECASE)
# TeX's own fonts: cmr10, cmbx12, cmti10, cmss10, cmtt10.
_TEX = re.compile(r"^(?:cm|ec|sf)(r|bx|b|ti|sl|ss|ssbx|tt|csc|mi|sy|ex)\d+$", re.IGNORECASE)

_BOLD = re.compile(r"bold|black|heavy|semibold|demibold|demi\b|extrabold|ultrabold|\bbd\b", re.IGNORECASE)
_ITALIC = re.compile(r"italic|oblique|\bit\b|\bita\b|kursiv", re.IGNORECASE)
# Words glued to the end of a PostScript name with no separator ("ArialMT", "TimesNewRomanPS",
# "ArialBold"). Only unambiguous ones: "Roman" or "Book" glued on may be part of the family.
_GLUED = re.compile(r"(?<=[a-z])(?:Bold|Italic|Oblique|BoldItalic|BoldOblique|MT|PS|PSMT)+$")
# Full names put the style after a space. "Black", "Book", "Light" and "Roman" stay: they are part
# of names such as "Arial Black" or "Times New Roman".
_SPACED = re.compile(r"\s+(?:Bold|Italic|Oblique|Regular|Normal|Semibold|SemiBold|Demibold|DemiBold|Extrabold|ExtraBold)$")

# Font descriptor flags from the PDF.
FLAG_ITALIC = 1 << 6
FLAG_FORCE_BOLD = 1 << 18


def _space_words(name: str) -> str:
    """"TimesNewRoman" into "Times New Roman" and "GFSDidot" into "GFS Didot"."""
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
    name = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return re.sub(r"\s+", " ", name.replace("_", " ")).strip()


def from_name(raw: str, flags: int = 0, weight: int = 0) -> Font:
    """Family, bold and italic from a name such as "ABCDEF+TimesNewRomanPS-BoldItalicMT"."""
    bold = weight >= 600 or bool(flags & FLAG_FORCE_BOLD)
    italic = bool(flags & FLAG_ITALIC)
    name = re.sub(r"^[A-Z]{6}\+", "", raw or "").strip()  # a subset tag
    if not name or _MEANINGLESS.match(name):
        return Font(None, bold, italic)

    tex = _TEX.match(name)
    if tex:
        kind = tex.group(1).lower()
        family = "Arial" if kind.startswith("ss") else "Courier New" if kind == "tt" else "Times New Roman"
        return Font(family, bold or "b" in kind, italic or kind in ("ti", "sl", "mi"))

    cut = re.search(r"[-,]", name)
    base = name[: cut.start()] if cut and cut.start() > 0 else name
    style = name[cut.start() + 1:] if cut and cut.start() > 0 else ""
    family, glued = base, ""
    for _ in range(4):
        m = _GLUED.search(family) or (None if cut else _SPACED.search(family))
        if not m or m.start() == 0:
            break
        glued = family[m.start():] + glued
        family = family[: m.start()].rstrip("-, ")
    spaced = _space_words(family)
    if re.match(r"^(?:lm ?roman|lmr)\d*", spaced, re.IGNORECASE):
        spaced = "Times New Roman"
    family = _ALIASES.get(spaced.lower(), spaced)
    styles = _space_words(f"{style} {glued}")
    return Font(
        family[:80] or None,
        bold or bool(_BOLD.search(styles)) or bool(re.search(r"bold|black|heavy", glued, re.IGNORECASE)),
        italic or bool(_ITALIC.search(styles)),
    )
