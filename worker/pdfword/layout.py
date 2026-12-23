"""From positioned text to a document: lines, paragraphs, headings, lists, tables and pictures.

A PDF only says where each piece of text is drawn. This step rebuilds what a word processor needs:
text that flows. Lines follow the order the PDF draws them in (which for office software is reading
order, columns included); a page whose order is scrambled is read top to bottom instead. Wrapped
lines are joined into paragraphs, a font clearly larger than the body text makes a heading, "1." or
a bullet at the start of a line makes a list item, ruled grids make tables, and text repeated in the
page margins becomes a real header or footer. Nothing is positioned: the result reflows when edited.

The approach is the one in the author's Greek Office editor (frontend/src/pdfImport).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from worker.pdfword.model import (
    Cell, Document, Image, Item, ListDef, ListLevel, Page, PageSetup, Paragraph, Picture, Run, Table,
)
from worker.pdfword.regions import Grid


@dataclass(eq=False)
class Line:
    page: int
    items: list[Item]
    seps: list[str]            # before each item: "", " " or "\t"
    left: float
    right: float
    baseline: float
    size: float
    rtl: bool
    text: str
    # Edges of the column the line sits in, from the lines it overlaps.
    col_left: float = 0.0
    col_right: float = 0.0


@dataclass
class Marker:
    format: str
    value: int                 # number or letter position; 0 for bullets
    suffix: str                # "." or ")" after a number, or the bullet character
    length: int                # characters of line text the marker and its spacing take
    x: float
    text_x: float


@dataclass(eq=False)
class Draft:
    kind: str                  # heading, paragraph, listItem
    page: int
    lines: list[Line]
    size: float
    top: float
    marker: Marker | None = None
    cont_left: float = 0.0     # left edge of the lines after the first


@dataclass(eq=False)
class Placed:
    """A table or a picture, waiting for its place among the text."""

    page: int
    top: float
    bottom: float
    left: float = 0.0
    picture: Picture | None = None
    grid: Grid | None = None
    cells: dict = field(default_factory=dict)


def _median(values, fallback):
    return sorted(values)[len(values) // 2] if values else fallback


def _percentile(values, p, fallback):
    if not values:
        return fallback
    s = sorted(values)
    return s[min(len(s) - 1, max(0, round((len(s) - 1) * p)))]


def _clamp(v, lo, hi):
    return min(hi, max(lo, v))


def _half(v):
    return round(v * 2) / 2


def _mode(pairs, fallback):
    """Most common value, weighted (by characters, usually)."""
    totals: dict = {}
    for key, weight in pairs:
        totals[key] = totals.get(key, 0) + weight
    return max(totals, key=totals.get) if totals else fallback


# ------------------------------------------------------------------------------------- lines

def _same_baseline(baseline, size, item):
    return abs(item.baseline - baseline) <= 0.45 * max(size, item.size)


def _interleave(items: list[Item]) -> list[Item]:
    """A stretch with another piece sitting inside it (a comma drawn separately between two words in a
    fallback font) is cut there, so that everything can be put in order."""
    queue, out = list(items), []
    while queue:
        item = queue.pop(0)
        inner = next((o for o in queue + out if not item.rtl and item.x + 0.5 < o.x < item.right - 0.5), None)
        pieces = _split(item, inner.x) if inner else None
        if pieces:
            queue[:0] = pieces
        else:
            out.append(item)
    return out


def _finish_line(page, items) -> Line:
    items = _interleave(items)
    total = sum(len(i.text) for i in items)
    rtl = sum(len(i.text) for i in items if i.rtl) * 2 > total
    ordered = sorted(items, key=lambda i: -i.right if rtl else i.x)
    size = _mode([(_half(i.size), len(i.text.strip())) for i in ordered], ordered[0].size)
    # The baseline of the line's own text, not of a superscript.
    main = [i for i in ordered if i.size >= size * 0.85]
    baseline = _mode([(round(i.baseline * 4) / 4, len(i.text)) for i in main], ordered[0].baseline)
    seps = [""]
    text = ordered[0].text
    for prev, cur in zip(ordered, ordered[1:]):
        gap = prev.x - cur.right if rtl else cur.x - prev.right
        sep = ""
        if gap > 2.5 * size:
            sep = "\t"
        elif prev.text.endswith(" ") or cur.text.startswith(" "):
            sep = ""
        elif gap > 0.18 * size or (cur.space_before and gap > 0.05 * size):
            sep = " "
        seps.append(sep)
        text += sep + cur.text
    left, right = min(i.x for i in ordered), max(i.right for i in ordered)
    return Line(page, ordered, seps, left, right, baseline, size, rtl, text, left, right)


def _gather(drafts: list[dict]) -> list[dict]:
    """Join pieces of one line that were drawn far apart in the file, such as words in a fallback
    font that fill holes left earlier. Separate columns are too far apart to be caught."""
    order = sorted(range(len(drafts)), key=lambda k: drafts[k]["baseline"])
    into: dict[int, int] = {}

    def root(k):
        while k in into:
            k = into[k]
        return k

    for a, k in enumerate(order):
        for j in order[a + 1: a + 40]:
            one, two = drafts[root(k)], drafts[root(j)]
            size = max(one["size"], two["size"])
            if drafts[j]["baseline"] - drafts[k]["baseline"] > 0.2 * size:
                break
            if one is two:
                continue
            gap = max(two["left"] - one["right"], one["left"] - two["right"])
            inside = (one["left"] <= two["left"] and two["right"] <= one["right"]) or (
                two["left"] <= one["left"] and one["right"] <= two["right"])
            if gap <= 0.6 * size or inside:
                keep, drop = sorted((root(k), root(j)))
                into[drop] = keep
                first, second = drafts[keep], drafts[drop]
                first["items"] += second["items"]
                first["left"], first["right"] = min(first["left"], second["left"]), max(first["right"], second["right"])
                first["size"] = size
    return [d for k, d in enumerate(drafts) if k not in into]


def _tabular(drafts) -> bool:
    """Short pieces, mostly sharing their baselines with others: a sheet of values, not prose."""
    if len(drafts) < 6:
        return False
    lengths = [sum(len(i.text) for i in d["items"]) for d in drafts]
    if _median(lengths, 0) > 14:
        return False
    levels: dict[int, int] = {}
    for d in drafts:
        levels[round(d["baseline"] / 2)] = levels.get(round(d["baseline"] / 2), 0) + 1
    return sum(n for n in levels.values() if n > 1) >= 0.6 * len(drafts)


def _rows(drafts) -> list[dict]:
    """One line per baseline, top to bottom."""
    out: list[dict] = []
    for d in sorted(drafts, key=lambda d: (d["baseline"], d["left"])):
        last = out[-1] if out else None
        if last and d["baseline"] - last["baseline"] <= 0.25 * max(d["size"], last["size"]):
            last["items"] += d["items"]
            last["left"], last["right"] = min(last["left"], d["left"]), max(last["right"], d["right"])
        else:
            out.append(dict(d, items=list(d["items"])))
    return out


def page_lines(items: list[Item], index: int) -> list[Line]:
    """Group a page's text into lines, in the order the PDF draws it."""
    drafts: list[dict] = []
    for item in items:
        if not item.text.strip():
            continue
        last = drafts[-1] if drafts else None
        target = None
        if last and _same_baseline(last["baseline"], last["size"], item) and item.x >= last["right"] - 0.5 * max(item.size, last["size"]):
            target = last
        else:
            # A piece drawn out of order: a list number drawn after its text, a superscript.
            for d in reversed(drafts[-4:-1]):
                if _same_baseline(d["baseline"], d["size"], item) and (item.x >= d["right"] - 1 or item.right <= d["left"] + 1):
                    target = d
                    break
        if target:
            target["items"].append(item)
            target["right"] = max(target["right"], item.right)
            target["left"] = min(target["left"], item.x)
            target["size"] = max(target["size"], item.size)
        else:
            drafts.append({"items": [item], "baseline": item.baseline, "size": item.size, "left": item.x, "right": item.right})
    drafts = _gather(drafts)
    if _tabular(drafts):
        drafts = _rows(drafts)
    lines = [_finish_line(index, d["items"]) for d in drafts]

    # A scrambled drawing order shows as lines that jump back up within the same column.
    jumps = sum(1 for a, b in zip(lines, lines[1:])
                if b.baseline < a.baseline - 0.5 * a.size and min(a.right, b.right) > max(a.left, b.left))
    if jumps > max(2, len(lines) * 0.15):
        lines.sort(key=lambda line: (round(line.baseline / max(1.0, 0.3 * line.size)), line.left))

    # Column edges: the extent of the lines each line shares horizontal space with. The right edge
    # comes from lines of the same size where there are enough of them: a heading may run wider
    # than a list or a quotation set in from the right beneath it.
    neighbours = lines if len(lines) <= 400 else None
    for k, line in enumerate(lines):
        lo, hi, hi_same, same = line.left, line.right, line.right, 0
        for other in neighbours if neighbours is not None else lines[max(0, k - 100): k + 100]:
            if other is line:
                continue
            overlap = min(line.right, other.right) - max(line.left, other.left)
            if overlap > 0.5 * min(line.right - line.left, other.right - other.left):
                lo, hi = min(lo, other.left), max(hi, other.right)
                if abs(other.size - line.size) <= max(0.6, 0.12 * line.size):
                    hi_same, same = max(hi_same, other.right), same + 1
        line.col_left, line.col_right = lo, hi_same if same >= 3 else hi
    _justified_edges(lines)
    return lines


def _justified_edges(lines: list[Line]) -> None:
    """A block set narrower than the text around it shows itself by lines ending at the same place."""
    start = 0
    for k in range(1, len(lines) + 1):
        if k < len(lines):
            a, b = lines[k - 1], lines[k]
            if abs(a.left - b.left) <= 2 and abs(a.size - b.size) <= 0.6 and 0 < b.baseline - a.baseline <= 2 * a.size:
                continue
        block = lines[start:k]
        start = k
        if len(block) < 4:
            continue
        edge = max(line.right for line in block[:-1])
        if sum(1 for line in block[:-1] if edge - line.right <= 1.5) >= max(3, 0.7 * (len(block) - 1)):
            for line in block:
                line.col_right = edge


def _widen_thin_columns(lines: list[Line], width: float) -> None:
    """With only a line or two reaching the right edge, the edge is a guess, and every short text
    would look like it ran to the end. Assume the right margin matches the left one instead."""
    for line in lines:
        if any(other.left >= line.col_right + 4 for other in lines):
            continue  # there's another column beside it
        near = line.col_right - 0.03 * (line.col_right - line.col_left)
        if sum(1 for other in lines if other.right >= near) < 3:
            line.col_right = max(line.col_right, width - line.col_left)


# ------------------------------------------------------------------- headers, footers, markers

_PAGE_NUMBER = re.compile(
    r"^(?:(?:page|p\.|σελίδα|σελ\.)\s*)?\d{1,4}(?:\s*(?:of|/|από|-)\s*\d{1,4})?$|^[-–—]\s*\d{1,4}\s*[-–—]$", re.IGNORECASE)


def _band(line: Line, pages: list[Page]):
    height = pages[line.page].height
    if line.baseline - line.size < height * 0.085:
        return "top"
    if line.baseline > height * 0.915:
        return "bottom"
    return None


def _line_key(line: Line, band: str):
    return band, re.sub(r"\s+", " ", re.sub(r"\d+", "#", line.text.lower())).strip()


def _running_lines(lines_by_page, pages, grids) -> dict[Line, tuple]:
    """Lines in the page margins that repeat on most pages, and lone page numbers there."""
    seen: dict[tuple, set] = {}
    for lines in lines_by_page:
        for line in lines:
            band = _band(line, pages)
            if band:
                seen.setdefault(_line_key(line, band), set()).add(line.page)
    text_pages = sum(1 for lines in lines_by_page if lines)
    # On two pages a header must be on both; on more, on at least three and 40% of them.
    need = 2 if text_pages <= 2 else max(3, -(-text_pages * 2 // 5))
    out = {}
    for n, lines in enumerate(lines_by_page):
        # A title that is all there is on its page isn't a header, however alike the titles are.
        others = [line for line in lines if not _band(line, pages)]
        if not (others or pages[n].images or grids[n]):
            continue
        largest = 1.15 * _median([line.size for line in others], 100.0)
        for line in lines:
            band = _band(line, pages)
            if band and line.size <= largest:
                key = _line_key(line, band)
                if len(seen[key]) >= need or _PAGE_NUMBER.match(line.text.strip()) or (
                        text_pages == 1 and _set_apart(line, band, lines, pages)):
                    out[line] = key
    return out


def _set_apart(line: Line, band: str, lines: list[Line], pages) -> bool:
    """On a single page nothing repeats: small print on its own in a margin is a header or footer."""
    others = [other for other in lines if _band(other, pages) != band]
    if len(others) < 3 or line.size > 0.92 * _median([other.size for other in others], line.size):
        return False
    nearest = min(other.baseline for other in others) if band == "top" else max(other.baseline for other in others)
    return abs(nearest - line.baseline) > 3 * line.size


# Symbol and Wingdings bullets arrive as private-use characters.
_PUA_BULLETS = {
    "\uf0b7": "•", "\uf0a7": "▪", "\uf0a8": "•", "\uf076": "❖", "\uf0d8": "➢",
    "\uf0fc": "✓", "\uf06e": "■", "\uf06c": "●", "\uf0e8": "➔",
}
_BULLET = re.compile(r"^([•●○◦▪▫■□‣⁃∙·\-–—*➢➤►▶✓✔→❖◆◇♦\ue000-\uf8ff])(\s+)")
_NUMBER = re.compile(r"^\(?(\d{1,3})([.)])(\s+)")
_LETTER = re.compile(r"^\(?([a-zA-Z])([.)])(\s+)")


def _marker(line: Line) -> Marker | None:
    t = line.text
    value = 0
    if m := _NUMBER.match(t):
        format_, value, suffix = "decimal", int(m[1]), m[2]
    elif m := _BULLET.match(t):
        char = m[1]
        format_ = "bullet"
        suffix = _PUA_BULLETS.get(char) or ("•" if "\ue000" <= char <= "\uf8ff" else "–" if char in "-*" else char)
    elif m := _LETTER.match(t):
        format_ = "lowerLetter" if m[1].islower() else "upperLetter"
        value, suffix = ord(m[1].lower()) - 96, m[2]
    else:
        return None
    length = len(m[0])
    first = line.items[0]
    if len(line.items) > 1 and first.text.strip() == t[:length].strip():
        text_x = line.items[1].x
    elif length < len(first.offsets):
        text_x = first.offsets[length]
    else:
        text_x = first.x + first.width * min(length, len(first.text)) / max(1, len(first.text))
    return Marker(format_, value, suffix, length, line.left, max(text_x, line.left + 0.5 * line.size))


def _fits(previous: Line, line: Line) -> bool:
    """Would the first word of this line have fitted on the one before? If so, it was not wrapped."""
    first = line.items[0]
    length = len(line.text.split()[0])
    if length < len(first.offsets):
        width = first.offsets[length] - first.x
    else:
        width = first.width
    return previous.right + 0.25 * line.size + width <= previous.col_right - 1


def _wrapped_sentence(previous: Line, line: Line, following: Line | None, marker: Marker,
                      earlier: list[Marker]) -> bool:
    """Is what looks like a list marker only a sentence that wrapped, as in "came to / 12. Then"?"""
    dash = marker.format == "bullet" and marker.suffix in ("-", "–", "—")
    if (marker.format == "bullet" and not dash) or previous.text.rstrip().endswith(":"):
        return False
    # Text wraps only when the next word didn't fit. A number past the first, with no list before it,
    # is a sentence's number even where the column's edge is only roughly known.
    if _fits(previous, line) and (dash or marker.value <= 1 or not _is_full(previous, line)):
        return False
    # A real list goes on.
    if any(m.format == marker.format and (dash and abs(m.x - marker.x) < 3 or not dash and m.value == marker.value - 1)
           for m in earlier):
        return False
    after = _marker(following) if following else None
    return not (after and after.format == marker.format and abs(after.x - marker.x) < 3
                and (dash or after.value == marker.value + 1))


# ------------------------------------------------------------------------------------ blocks

def _same_level(a: Marker, b: Marker, size: float) -> bool:
    """They start at the same place, or their text does and the markers differ by about a digit
    (numbers set flush right: " 9." and "10.")."""
    return abs(a.x - b.x) < 4 or (abs(a.text_x - b.text_x) < 3 and abs(a.x - b.x) < 1.2 * size)


def _is_full(line: Line, following: Line | None) -> bool:
    """Did the line run to the edge of its column, so the next one carries on its paragraph?
    Word processors wrap when the next word doesn't fit, so the test is whether the next line's
    first word would have fitted in the space left."""
    width = line.col_right - line.col_left
    if line.right >= line.col_right - max(2.5 * line.size, 0.08 * width):
        return True
    if following is None:
        return False
    first = following.items[0]
    word = re.match(r"\S*", first.text)[0]
    word_width = first.width * len(word) / max(1, len(first.text))
    return line.right + 0.25 * line.size + word_width > line.col_right - 1


def _margins_in_place(lines: list[Line], pages) -> list[Line]:
    """Whatever stayed in the top margin reads first, however late it was drawn."""
    top = [line for line in lines if _band(line, pages) == "top"]
    if not top or len(top) == len(lines):
        return lines
    rest = [line for line in lines if _band(line, pages) != "top"]
    if max(line.baseline for line in top) >= min(line.baseline for line in rest):
        return lines
    return sorted(top, key=lambda line: line.baseline) + rest


def _footnotes_last(lines: list[Line]) -> list[Line]:
    """Some writers draw footnotes before the text: a first run that sits below all the rest goes last."""
    for early in range(1, int(len(lines) * 0.4) + 1):
        floor = max(line.baseline for line in lines[early:])
        if all(line.baseline > floor for line in lines[:early]):
            return lines[early:] + lines[:early]
    return lines


def _is_centred(line: Line) -> bool:
    width = line.col_right - line.col_left
    left, right = line.left - line.col_left, line.col_right - line.right
    return left > 6 and abs(left - right) <= max(4, 0.04 * width)


def _align(lines: list[Line], page: Page, setup: PageSetup) -> str:
    text_width = page.width - setup.left - setup.right
    if len(lines) <= 2 and all(abs((line.left + line.right) / 2 - page.width / 2) <= 0.015 * page.width
                               and line.left - setup.left > 0.08 * text_width for line in lines):
        return "center"
    if all(_is_centred(line) and (k == len(lines) - 1 or line.right - line.left < 0.92 * (line.col_right - line.col_left))
           for k, line in enumerate(lines)):
        return "center"
    if len(lines) == 1:
        line = lines[0]
        width = line.col_right - line.col_left
        return "right" if abs(line.col_right - line.right) <= 3 and line.left - line.col_left > 0.3 * width else "left"
    if len(lines) >= 3 and all(abs(line.col_right - line.right) <= max(1.5, 0.008 * (line.col_right - line.col_left))
                               for line in lines[:-1]):
        return "both"
    return "left"


class _Words:
    """The document's own words, to tell a word broken at a line end from one with a real hyphen."""

    def __init__(self, lines):
        self.seen = {w.lower() for line in lines for w in re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", line.text)}

    def unbreak(self, before: str, after: str) -> str | None:
        """The text before the line break, without its hyphen, if that's what the document writes elsewhere."""
        head = re.search(r"([^\W\d_]+)-$", before)
        tail = re.match(r"([^\W\d_]+)", after)
        if not head or not tail or not tail[1][0].islower():
            return None
        if (head[1] + tail[1]).lower() in self.seen and f"{head[1]}-{tail[1]}".lower() not in self.seen:
            return before[:-1]
        return None


def _runs(lines: list[Line], words: _Words, size: float, family: str | None, skip: int = 0) -> list[Run]:
    """The lines' text as formatted runs, without the list marker when it becomes a real list."""
    runs: list[Run] = []

    def push(text, style: Run):
        if not text:
            return
        last = runs[-1] if runs else None
        if last and (last.bold, last.italic, last.size, last.family, last.superscript, last.color, last.underline) == (
                style.bold, style.italic, style.size, style.family, style.superscript, style.color, style.underline):
            last.text += text
        else:
            runs.append(replace(style, text=text))

    previous = ""
    for n, line in enumerate(lines):
        for k, item in enumerate(line.items):
            sep = line.seps[k]
            if k == 0 and n:
                if re.search(r"[^\W\d_][-\u2010]$", previous.rstrip()) and re.match(r"[^\W\d_]", item.text):
                    sep = ""
                    # U+2010 is put there by automatic hyphenation; "-" may be part of the word.
                    broken = previous.rstrip().endswith("\u2010") or words.unbreak(previous.rstrip(), item.text) is not None
                    if broken and runs and runs[-1].text.endswith(("-", "\u2010")):
                        runs[-1].text = runs[-1].text[:-1]
                else:
                    sep = " "
            superscript = item.size < 0.85 * line.size and item.baseline < line.baseline - 0.2 * line.size
            style = Run(
                "", item.font.bold, item.font.italic,
                None if superscript or abs(item.size - size) <= 0.6 else _half(item.size),
                item.font.family if item.font.family and item.font.family != family else None,
                superscript, item.color, underline=item.underline,
            )
            if sep and runs:
                runs[-1].text += sep  # separators take the formatting of the text before them
            elif sep:
                push(sep, style)
            push(item.text, style)
            previous = item.text

    while skip > 0 and runs:
        if len(runs[0].text) <= skip:
            skip -= len(runs.pop(0).text)
        else:
            runs[0].text, skip = runs[0].text[skip:], 0
    if runs:
        runs[0].text = runs[0].text.lstrip()
        runs[-1].text = runs[-1].text.rstrip()
    for run in runs:
        run.text = re.sub(r" {2,}", " ", run.text)
    for a, b in zip(runs, runs[1:]):
        if a.text.endswith(" "):
            b.text = b.text.lstrip(" ")
    return [run for run in runs if run.text]


def _tab_stops(line: Line, origin: float) -> list[float]:
    return [round(item.x - origin, 1) for item, sep in zip(line.items, line.seps) if sep == "\t" and item.x > origin]


# ------------------------------------------------------------------------------------- tables

def _split(item: Item, x: float) -> tuple[Item, Item] | None:
    """Cut an item that runs across a cell border."""
    at = next((k for k, left in enumerate(item.offsets) if left >= x - 0.5), None)
    if not at or at >= len(item.text):
        return None
    head, tail = item.text[:at].rstrip(), item.text[at:].lstrip()
    if not head or not tail:
        return None
    first = len(item.text) - len(tail)
    start = item.offsets[first]
    return (
        replace(item, text=head, width=max(0.0, min(x, item.offsets[at]) - item.x), offsets=item.offsets[:len(head)]),
        replace(item, text=tail, x=start, width=max(0.0, item.right - start), space_before=True, offsets=item.offsets[first:]),
    )


def take_table_text(page: Page, grids: list[Grid]) -> list[dict]:
    """Move each table's text out of the page and into its cells: {cell: [items]} per table."""
    contents: list[dict] = [{} for _ in grids]
    owners = []
    for grid in grids:
        owner = {}
        for (r, col), (height, width) in grid.cells.items():
            for dr in range(height):
                for dc in range(width):
                    owner[(r + dr, col + dc)] = (r, col)
        owners.append(owner)

    rest: list[Item] = []
    queue = list(reversed(page.items))
    while queue:
        item = queue.pop()
        middle = item.baseline - 0.3 * item.size
        for grid, owner, cells in zip(grids, owners, contents):
            x0, y0, x1, y1 = grid.box
            if not (y0 - 1 <= middle <= y1 + 1 and item.right > x0 and item.x < x1):
                continue
            row = next((k for k in range(len(grid.ys) - 1) if middle < grid.ys[k + 1]), len(grid.ys) - 2)
            pieces = None
            for k in range(1, len(grid.xs) - 1):
                x = grid.xs[k]
                if item.x < x - 1 and item.right > x + 1 and owner[(row, k - 1)] != owner[(row, k)]:
                    pieces = _split(item, x)
                    if pieces:
                        break
            if pieces:
                queue += reversed(pieces)
                break
            centre = item.x + item.width / 2
            if not x0 - 1 <= centre <= x1 + 1:
                continue
            col = next((k for k in range(len(grid.xs) - 1) if centre < grid.xs[k + 1]), len(grid.xs) - 2)
            cells.setdefault(owner[(row, col)], []).append(item)
            break
        else:
            rest.append(item)
    page.items = rest
    return contents


def _cell_paragraphs(items, box, words, body_size, family) -> list[Paragraph]:
    x0, _y0, x1, _y1 = box
    lines = page_lines(items, 0)
    groups: list[list[Line]] = []
    for line in lines:
        line.col_left, line.col_right = x0 + 4, x1 - 4
    for n, line in enumerate(lines):
        previous = groups[-1][-1] if groups else None
        marker = _marker(line)
        if (previous and abs(line.size - previous.size) <= 0.6 and 0 < line.baseline - previous.baseline < 2 * line.size
                and _is_full(previous, line)
                and (not marker or _wrapped_sentence(previous, line, lines[n + 1] if n + 1 < len(lines) else None,
                                                     marker, [m for g in groups if (m := _marker(g[0]))]))):
            groups[-1].append(line)
        else:
            groups.append([line])
    out = []
    for group in groups:
        left = min(line.left for line in group) - x0
        right = x1 - max(line.right for line in group)
        align = "left"
        if all(abs((line.left - x0) - (x1 - line.right)) <= max(3, 0.06 * (x1 - x0)) for line in group) and left > 6:
            align = "center"
        elif right <= 8 and left > max(10, 0.25 * (x1 - x0)):
            align = "right"
        size = group[0].size
        out.append(Paragraph(
            _runs(group, words, size, family), align=align,
            size=_half(size) if abs(size - body_size) > 0.6 else None, rtl=group[0].rtl,
            tabs=_tab_stops(group[0], x0 + 4),
        ))
    return out


def _table(placed: Placed, words, body_size, family, margin_left, text_width) -> Table:
    grid = placed.grid
    widths = [b - a for a, b in zip(grid.xs, grid.xs[1:])]
    scale = min(1.0, (text_width + 12) / sum(widths))
    columns = [w * scale for w in widths]
    covered = {}
    for (r, col), (height, width) in grid.cells.items():
        for dr in range(height):
            covered[(r + dr, col)] = (r, col, width, height)
    # Cells are padded no more than the tightest one was, or narrow columns would wrap.
    insets = [min(i.x for i in found) - grid.xs[col] for (_r, col), found in placed.cells.items() if found]
    margin = _clamp(min(insets, default=4), 1, 4)
    rows = []
    for r in range(len(grid.ys) - 1):
        row, col = [], 0
        while col < len(columns):
            anchor_row, anchor_col, width, height = covered[(r, col)]
            anchor = (anchor_row, anchor_col)
            paragraphs, valign = [], "top"
            if anchor_row == r and anchor in placed.cells:
                box = (grid.xs[anchor_col], grid.ys[r], grid.xs[anchor_col + width], grid.ys[r + height])
                paragraphs = _cell_paragraphs(placed.cells[anchor], box, words, body_size, family)
                above = min(i.baseline - i.size for i in placed.cells[anchor]) - box[1]
                below = box[3] - max(i.baseline + 0.25 * i.size for i in placed.cells[anchor])
                if above > 0.5 * body_size and above > 0.6 * below:
                    valign = "center" if above < 1.7 * max(below, 1) else "bottom"
                elif above > 3 and paragraphs:
                    paragraphs[0].space_before = min(above - 2, 12)
            merge = None if height == 1 else "restart" if anchor_row == r else "continue"
            row.append(Cell(paragraphs, sum(columns[col:col + width]), width, merge, grid.shades.get(anchor), valign,
                            r in grid.ruled, r + 1 in grid.ruled))
            col += width
        rows.append(row)
    indent = _clamp(grid.xs[0] - margin_left, 0, max(0, text_width - sum(columns)))
    return Table(columns, rows, [b - a for a, b in zip(grid.ys, grid.ys[1:])], indent, grid.bordered, margin=margin)


# ------------------------------------------------------------------------------- the document

def _content_end(blocks: list, page: Page, body_size: float, setup: PageSetup) -> tuple[float, float]:
    """Where a page's text stops, and how low it could have gone. A footnote sits at the foot of
    its page however little the page holds, so it doesn't count: what is under a short separator
    line, or small print set apart at the bottom."""
    spans = sorted((b.lines[0].baseline - b.size, b.lines[-1].baseline, b.size) if isinstance(b, Draft)
                   else (b.top, b.bottom, body_size) for b in blocks)
    floor = page.height - setup.bottom
    for shape in page.shapes:
        for x0, y0, x1, y1 in shape.rules:
            if (y1 - y0 < 2 and 40 <= x1 - x0 <= 0.45 * page.width and x0 <= setup.left + 10 and y0 > page.height / 2
                    and y0 < floor and spans[0][1] < y0 < spans[-1][0] + 2):
                floor = y0
    spans = [s for s in spans if s[0] < floor - 2] or spans
    while len(spans) > 1:
        top, _bottom, size = spans[-1]
        if size > 0.92 * body_size or top - max(s[1] for s in spans[:-1]) < 3 * body_size:
            break
        floor = min(floor, top)
        spans.pop()
    return max(s[1] for s in spans), floor

def _running_parts(running, pages, lines_by_page, words, body_size, family, setup: PageSetup, doc: Document):
    """Make real headers and footers from the repeated lines, with live page numbers."""
    numbers: dict[tuple, list] = {}
    for line, key in running.items():
        numbers.setdefault(key, []).append((line.page, [int(n) for n in re.findall(r"\d+", line.text)]))

    for band, target in (("top", doc.header), ("bottom", doc.footer)):
        here = sorted({line.page for line, key in running.items() if key[0] == band})
        if not here:
            continue
        page = 1 if 1 in here else here[0]
        lines = sorted((line for line, key in running.items() if key[0] == band and line.page == page),
                       key=lambda line: line.baseline)
        for line in lines:
            seen = numbers[running[line]]
            fields = []
            for k in range(len(re.findall(r"\d+", line.text))):
                values = [(p, n[k]) for p, n in seen if k < len(n)]
                if all(v == p + 1 for p, v in values):
                    fields.append("PAGE")
                elif all(v == len(pages) for _p, v in values):
                    fields.append("NUMPAGES")
                else:
                    fields.append(None)
            runs, k = [], 0
            for run in _runs([line], words, line.size, family):
                for part in re.split(r"(\d+)", run.text):
                    if not part:
                        continue
                    piece = replace(run, text=part, size=None, superscript=False)
                    if part.isdigit():
                        piece.field = fields[k] if k < len(fields) else None
                        k += 1
                    runs.append(piece)
            width = pages[page].width
            centre = (line.left + line.right) / 2
            text_width = width - setup.left - setup.right
            align, indent = "left", max(0.0, line.left - setup.left)
            tabs = _tab_stops(line, setup.left)
            if abs(centre - (setup.left + text_width / 2)) < text_width * 0.05:
                align, indent = "center", 0.0
            elif not tabs and line.right > width - setup.right - 0.05 * text_width and line.left > width / 2:
                align, indent = "right", 0.0
            target.append(Paragraph(runs, align=align, indent=indent, tabs=tabs, rtl=line.rtl,
                                    size=_half(line.size) if abs(line.size - body_size) > 0.6 else None))
    first_has = any(line.page == 0 for line in running)
    doc.title_page = bool(running) and not first_has and bool(lines_by_page[0])


def layout(pages: list[Page], grids: list[list[Grid]], title: str | None = None) -> Document:
    tables_text = [take_table_text(page, page_grids) for page, page_grids in zip(pages, grids)]
    all_lines = [page_lines(page.items, i) for i, page in enumerate(pages)]
    for page, lines in zip(pages, all_lines):
        _widen_thin_columns(lines, page.width)
    running = _running_lines(all_lines, pages, grids)
    lines_by_page = [_margins_in_place(_footnotes_last([line for line in lines if line not in running]), pages)
                     for lines in all_lines]
    body_lines = [line for lines in lines_by_page for line in lines]
    cell_items = [i for page in tables_text for table in page for cell in table.values() for i in cell]
    words = _Words([line for lines in all_lines for line in lines])

    items = [i for line in body_lines for i in line.items] or cell_items
    body_size = _mode([(_half(i.size), len(i.text.strip())) for i in items], 11.0)
    family = _mode([(i.font.family, len(i.text.strip())) for i in items + cell_items if i.font.family], None)

    # How far apart consecutive lines of one paragraph are, as a multiple of the font size.
    leads = []
    for lines in lines_by_page:
        for a, b in zip(lines, lines[1:]):
            dy = b.baseline - a.baseline
            if (abs(a.size - b.size) < 0.5 and 0.5 * a.size < dy < 2.5 * a.size and abs(a.left - b.left) < 2 * a.size
                    and _is_full(a, b)):
                leads.append(dy / a.size)
    lead = _clamp(_median(leads, 1.2), 1, 2)

    def is_heading_size(size):
        return size >= body_size * 1.15 and size - body_size >= 1.5

    # The Word page, from where the content sits.
    first = next((p for p, lines in zip(pages, lines_by_page) if lines), pages[0] if pages else Page(595, 842))
    width, height = first.width, first.height
    lefts = [line.left for line in body_lines]
    rights = [line.right for line in body_lines]
    left = _percentile(lefts, 0.05, 72)
    # The longest lines show where text wraps. A little slack, so different font metrics don't push
    # the last word of each full line onto a line of its own.
    right = width - _percentile(rights, 0.995, width - 72) - 2
    for page, page_grids in zip(pages, grids):
        if page.width == width:
            for grid in page_grids:
                left, right = min(left, grid.xs[0]), min(right, width - grid.xs[-1])
    if body_lines or cell_items:
        # Where content starts and ends on the fullest pages. A page that stops early says nothing
        # about the bottom margin, so that one is never taken to be larger than the top.
        tops = [line.baseline - line.size for line in body_lines] + [g.ys[0] for gs in grids for g in gs]
        bottoms = [line.baseline + 0.3 * line.size for line in body_lines] + [g.ys[-1] for gs in grids for g in gs]
        top = _clamp(min(tops, default=72), 18, 144)
        setup = PageSetup(
            width, height, top, _clamp(right, 18, 144),
            _clamp(min(height - max(bottoms, default=height - 72), top), 18, 144), _clamp(left, 18, 144),
        )
        # Headers and footers stay as far from the paper's edge as they were.
        heads = [line.baseline - line.size for line in running if _band(line, pages) == "top"]
        feet = [pages[line.page].height - line.baseline - 0.3 * line.size for line in running if _band(line, pages) == "bottom"]
        setup.header_at = _clamp(min(heads, default=setup.top / 2), 6, setup.top)
        setup.footer_at = _clamp(min(feet, default=setup.bottom / 2), 6, setup.bottom)
    else:  # nothing but pictures: a scan should fill its page
        setup = PageSetup(width, height, 0, 0, 0, 0)
    text_width = max(72, width - setup.left - setup.right)
    text_height = max(72, height - setup.top - setup.bottom)

    doc = Document(body_size=body_size, family=family, title=title, line_spacing=_clamp(lead / 1.17, 0.95, 2.0))
    doc.pages = [replace(setup, width=p.width, height=p.height) for p in pages]
    _running_parts(running, pages, lines_by_page, words, body_size, family, setup, doc)
    _running_pictures(pages, doc, setup)

    def continues(cur: Draft, line: Line, heading: bool) -> bool:
        prev = cur.lines[-1]
        s = max(prev.size, line.size)
        if heading != (cur.kind == "heading"):
            return False
        # Mixed sizes within one paragraph are common; headings are told apart by size class above,
        # so this only has to catch a clearly different block of text.
        if abs(line.size - cur.size) > max(0.6, 0.12 * cur.size):
            return False
        dy = line.baseline - prev.baseline
        if dy <= 0.3 * s or dy > lead * s * 1.45 + 1:
            return False
        if cur.kind == "heading":
            # A wrapped heading keeps tight spacing and the same alignment; a new one doesn't.
            aligned = abs(line.left - prev.left) <= 0.6 * s or (_is_centred(line) and _is_centred(prev))
            return len(cur.lines) < 6 and aligned and dy <= max(lead, 1.2) * s * 1.2 and not _NUMBER.match(line.text)
        if not _is_full(prev, line):
            return False
        if cur.kind == "listItem":
            m = cur.marker
            if abs(line.left - m.x) <= 3:  # a list typed without a hanging indent
                return not _fits(prev, line)
            return line.left > m.x + 0.4 * s and abs(line.left - (cur.cont_left if len(cur.lines) > 1 else m.text_x)) <= max(4, 0.8 * s)
        if len(cur.lines) == 1:
            indent = prev.left - line.left
            return -max(3, 0.4 * s) <= indent <= 6 * s
        return abs(line.left - cur.cont_left) <= max(3, 0.4 * s)

    # Lines into blocks, page by page.
    flow: list = []
    for index, (page, lines) in enumerate(zip(pages, lines_by_page)):
        blocks: list = []
        for n, line in enumerate(lines):
            heading = is_heading_size(line.size)
            marker = None if heading else _marker(line)
            cur = blocks[-1] if blocks else None
            if marker and cur and cur.kind != "heading":
                prev = cur.lines[-1]
                # Where the block's running text starts.
                start = cur.cont_left if len(cur.lines) > 1 else cur.marker.text_x if cur.marker else prev.left
                in_place = (abs(line.left - start) <= max(4, 0.8 * line.size)
                            or (cur.marker is not None and abs(line.left - cur.marker.x) <= 3)
                            or (cur.marker is None and len(cur.lines) == 1 and 0 <= prev.left - line.left <= 6 * line.size))
                if (in_place and 0.3 * line.size < line.baseline - prev.baseline <= lead * line.size * 1.25 + 1
                        and _wrapped_sentence(prev, line, lines[n + 1] if n + 1 < len(lines) else None, marker,
                                              [b.marker for b in blocks if b.marker])):
                    marker = None
            if cur and not marker and continues(cur, line, heading):
                if len(cur.lines) == 1:
                    cur.cont_left = line.left
                cur.lines.append(line)
                continue
            kind = "heading" if heading else "listItem" if marker else "paragraph"
            blocks.append(Draft(kind, index, [line], line.size, line.baseline - line.size, marker))

        # Tables and pictures go where they stand on the page.
        others = [Placed(index, g.ys[0], g.ys[-1], g.xs[0], grid=g, cells=cells)
                  for g, cells in zip(grids[index], tables_text[index])]
        for picture in page.images:
            if picture.width < 6 or picture.height < 6:
                continue
            # A picture under the whole page behind real text is a background or the scan of an OCR'd page.
            if (lines or grids[index]) and picture.width * picture.height >= 0.85 * page.width * page.height:
                continue
            others.append(Placed(index, picture.top, picture.top + picture.height, picture.x, picture=picture))
        # Right to left among equals, so that each goes in front of the one on its right.
        for entry in sorted(others, key=lambda e: (round(e.top / 4), e.left), reverse=True):
            at = next((k for k, b in enumerate(blocks) if b.top >= entry.top - 1), len(blocks))
            blocks.insert(at, entry)
        flow.append(blocks)

    # A page that stops well short of the bottom was ended on purpose: keep the break.
    breaks = set()
    for index in range(1, len(flow)):
        before, here = flow[index - 1], flow[index]
        if not before or not here:
            continue
        end, floor = _content_end(before, pages[index - 1], body_size, setup)
        textless = not lines_by_page[index] and not grids[index]
        slides = pages[index - 1].width > pages[index - 1].height  # each landscape page is its own unit
        first = here[0]
        needed = (min(first.lines[-1].baseline - first.lines[0].baseline + first.size, 4 * lead * first.size)
                  if isinstance(first, Draft) else first.bottom - first.top)
        # Stopping well short, or leaving room that what came next would easily have filled.
        if textless or slides or end < floor - 0.25 * text_height or floor - end > needed + 4 * body_size:
            breaks.add(id(here[0]))
    placed = [b for blocks in flow for b in blocks]

    # A paragraph that runs on over a page break is one paragraph.
    joined: list = []
    for b in placed:
        prev = joined[-1] if joined else None
        if (isinstance(prev, Draft) and isinstance(b, Draft) and id(b) not in breaks and b.kind == "paragraph"
                and prev.lines[-1].page + 1 == b.page and prev.kind in ("paragraph", "listItem")
                and abs(prev.size - b.size) <= 0.6 and _is_full(prev.lines[-1], b.lines[0])
                and not re.search(r"[.!?:;…\"”»)\]]$", prev.lines[-1].text.strip())
                and (prev.kind == "paragraph" or abs(b.lines[0].left - (prev.cont_left if len(prev.lines) > 1 else prev.marker.text_x))
                     <= max(4, 0.8 * b.size))):
            prev.lines.extend(b.lines)
            continue
        joined.append(b)

    # The space the PDF leaves between paragraphs.
    gaps = [b.lines[0].baseline - a.lines[-1].baseline - lead * b.size
            for a, b in zip(joined, joined[1:])
            if isinstance(a, Draft) and isinstance(b, Draft) and a.page == b.page and a.kind == b.kind == "paragraph"
            and 0 < b.lines[0].baseline - a.lines[-1].baseline < 4 * b.size]
    doc.space_after = _clamp(_median(gaps, 6.0), 0, 18)
    list_gaps = [b.lines[0].baseline - a.lines[-1].baseline - lead * b.size
                 for a, b in zip(joined, joined[1:])
                 if isinstance(a, Draft) and isinstance(b, Draft) and a.page == b.page and a.kind == b.kind == "listItem"
                 and 0 < b.lines[0].baseline - a.lines[-1].baseline < 4 * b.size]
    doc.list_space = _clamp(_median(list_gaps, 2.0), 0, 18)

    # Heading levels: sizes within about 12% of each other are one level.
    headings = [b for b in joined if isinstance(b, Draft) and b.kind == "heading"]
    for h in headings:
        if len(h.lines) > 3 or sum(len(line.text) for line in h.lines) > 250:
            h.kind = "paragraph"  # large print, not a heading
    headings = [h for h in headings if h.kind == "heading"]
    clusters: list[list[float]] = []
    for size in sorted({_half(h.size) for h in headings}, reverse=True):
        if clusters and size >= clusters[-1][0] * 0.88:
            clusters[-1].append(size)
        else:
            clusters.append([size])

    def level_of(size):
        found = next((i for i, c in enumerate(clusters) if _half(size) in c), 0)
        return _clamp(found + 1, 1, 3)

    for level in range(1, min(3, len(clusters)) + 1):
        its = [i for h in headings if level_of(h.size) == level for line in h.lines for i in line.items]
        bold = sum(len(i.text) for i in its if i.font.bold) * 2 >= sum(len(i.text) for i in its)
        doc.headings.append((_mode([(_half(i.size), len(i.text)) for i in its], clusters[level - 1][0]), bold))
    if not doc.headings:
        doc.headings = [(_half(body_size * 1.45), True)]

    list_of, level_of_item, literal = _lists(joined, doc)

    # Out to blocks.
    previous = None  # (block, source) before this one, to measure the space between them

    def emit(block, source):
        nonlocal previous
        first_on_page = previous is None or block.page_break
        if first_on_page and isinstance(block, Paragraph) and block.heading:
            block.space_before = 0
        if previous and not block.page_break:
            _spacing(previous[0], previous[1], block, source, lead)
        doc.blocks.append(block)
        previous = (block, source)

    for b in joined:
        page_break = id(b) in breaks
        if isinstance(b, Placed):
            if b.grid is not None:
                table = _table(b, words, body_size, family, setup.left, text_width)
                table.page, table.page_break = b.page, page_break
                emit(table, b)
            else:
                emit(_image(b.picture, b.page, page_break, pages[b.page], setup, text_width, text_height,
                            scan=not lines_by_page[b.page] and not grids[b.page]), b)
            continue
        is_list = b in list_of
        runs = _runs(b.lines, words, b.size, family, b.marker.length if is_list else 0)
        if not runs:
            continue
        first = b.lines[0]
        common = {"runs": runs, "page": b.page, "page_break": page_break, "rtl": first.rtl,
                  "shade": _shade(b.lines, pages[first.page])}
        size = _half(b.size) if abs(b.size - body_size) > 0.6 else None
        if b.kind == "heading":
            emit(Paragraph(heading=level_of(b.size), align=_align(b.lines, pages[first.page], setup), **common), b)
        elif is_list:
            emit(Paragraph(list_id=list_of[b], level=level_of_item[b], size=size, **common), b)
        else:
            col_left = min(line.col_left for line in b.lines)
            if b in literal:  # a list that couldn't be numbered keeps its marker and hangs the rest
                indent = b.marker.text_x - col_left
                first_line = -(b.marker.text_x - b.marker.x)
                align = "left"
            else:
                cont = b.cont_left if len(b.lines) > 1 else first.left
                indent, first_line = cont - col_left, first.left - cont
                align = _align(b.lines, pages[first.page], setup)
            tiny = 0.5 * b.size
            if align in ("center", "right"):
                indent = first_line = 0
            emit(Paragraph(
                align=align, size=size, tabs=_tab_stops(first, col_left),
                indent=indent if indent > tiny else 0.0,
                first_line=first_line if abs(first_line) > tiny else 0.0,
                **common,
            ), b)
    return doc


def _shade(lines: list[Line], page: Page) -> str | None:
    """The colour of a box drawn behind all of a paragraph: a call-out, a banner, a block of code."""
    lines = [line for line in lines if line.page == lines[0].page]
    left, right = min(line.left for line in lines), max(line.right for line in lines)
    top, bottom = lines[0].baseline - 0.6 * lines[0].size, lines[-1].baseline
    boxes = [s for s in page.shapes
             if s.fill and s.x0 <= left + 1 and s.x1 >= right - 1 and s.y0 <= top and s.y1 >= bottom
             and s.y1 - s.y0 < 0.6 * page.height]
    return min(boxes, key=lambda s: (s.x1 - s.x0) * (s.y1 - s.y0)).fill if boxes else None


def _spacing(before, source, after, following, lead) -> None:
    """Keep the space the PDF left between two blocks on the same page."""
    if isinstance(source, Draft):
        page, bottom = source.lines[-1].page, source.lines[-1].baseline
    else:
        page, bottom = source.page, source.bottom
    if page != following.page:
        return
    if isinstance(following, Draft):
        # Baseline to baseline for text under text; top of the capitals for text under a picture.
        height = lead * following.size if isinstance(source, Draft) else following.size
        gap = following.lines[0].baseline - height - bottom
    else:
        gap = following.top - bottom - (0.25 * source.size if isinstance(source, Draft) else 0)
    if gap < -6:  # side by side, or the next column
        return
    gap = round(_clamp(gap, 0, 48), 1)
    heading = isinstance(after, Paragraph) and after.heading
    if isinstance(before, Paragraph):
        before.space_after = 0 if heading else gap
    if heading or (not isinstance(before, Paragraph) and not isinstance(after, Table)):
        after.space_before = gap


def _lists(blocks, doc: Document):
    """Consecutive items, by indent level; numbered only when the numbers really count up."""
    list_of: dict[Draft, int] = {}
    level_of: dict[Draft, int] = {}
    literal: set[Draft] = set()
    run: list[Draft] = []

    def flush():
        if not run:
            return
        reps: list[Marker] = []
        for item in run:
            if not any(_same_level(r, item.marker, item.size) for r in reps):
                reps.append(item.marker)
        reps.sort(key=lambda m: m.x)
        levels: dict[int, ListLevel] = {}
        following: dict[int, int] = {}
        ok = True
        for item in run:
            m = item.marker
            level = min(2, next((k for k, r in enumerate(reps) if _same_level(r, m, item.size)), 0))
            known = levels.get(level)
            if known is None:
                levels[level] = ListLevel(m.format, m.suffix, 1 if m.format == "bullet" else m.value,
                                          max(0.0, m.text_x - item.lines[0].col_left), max(6.0, m.text_x - m.x))
            elif known.format != m.format or (m.format != "bullet" and known.suffix != m.suffix):
                ok = False
            if m.format != "bullet":
                if level in following and m.value != following[level]:
                    ok = False
                following[level] = m.value + 1
            for deeper in [k for k in following if k > level]:  # deeper levels start again
                del following[deeper]
            level_of[item] = level
        if len(run) < 2 and all(i.marker.format in ("lowerLetter", "upperLetter") for i in run):
            ok = False  # "A. Smith" is a name, not a list
        if ok and sorted(levels) == list(range(len(levels))):
            number = len(doc.lists) + 1
            doc.lists.append(ListDef(number, [levels[k] for k in sorted(levels)]))
            for item in run:
                list_of[item] = number
        else:
            literal.update(run)
        run.clear()

    for block in blocks:
        if not (isinstance(block, Draft) and block.kind == "listItem"):
            flush()
            continue
        # A different kind of marker at the top level, or numbering that starts again, begins a new
        # list: a bulleted list straight after a numbered one is two lists, not one broken one.
        if run:
            top, m = run[0].marker, block.marker
            if _same_level(top, m, block.size) and (
                    m.format != top.format or (m.format != "bullet" and (m.suffix != top.suffix or m.value == 1))):
                flush()
        run.append(block)
    flush()
    return list_of, level_of, literal


def _image(picture: Picture, page_number, page_break, page: Page, setup: PageSetup, text_width, text_height, scan) -> Image:
    w, h = picture.width, picture.height
    room = text_height - 2 if scan else min(text_height * 1.5, page.height - 36)
    scale = min(1, text_width / w, room / h)
    w, h = w * scale, h * scale
    centred = abs(picture.x + picture.width / 2 - (setup.left + text_width / 2)) < text_width * 0.06
    return Image(picture, w, h, "center" if centred else "left",
                 0.0 if centred else _clamp(picture.x - setup.left, 0, max(0, text_width - w)),
                 page_break, page_number)


def _running_pictures(pages: list[Page], doc: Document, setup: PageSetup) -> None:
    """A logo repeated in the margin of most pages goes in the header or footer, once."""
    seen: dict[tuple, list] = {}
    for n, page in enumerate(pages):
        for picture in page.images:
            top = picture.top + picture.height < page.height * 0.14
            if top or picture.top > page.height * 0.86:
                seen.setdefault((top, picture.digest), []).append((n, picture))
    need = 2 if len(pages) <= 2 else max(3, -(-len(pages) * 2 // 5))
    text_width = max(72, setup.width - setup.left - setup.right)
    for (top, _digest), found in seen.items():
        if len({n for n, _p in found}) < need:
            continue
        for n, picture in found:
            pages[n].images.remove(picture)
        n, picture = found[0]
        image = _image(picture, n, False, pages[n], setup, text_width, pages[n].height * 0.14, scan=True)
        (doc.header if top else doc.footer).insert(0, image)
