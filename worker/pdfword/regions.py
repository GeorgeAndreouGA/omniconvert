"""What the lines and boxes on a page amount to: tables with ruled borders, and drawings.

A drawing (a chart, a diagram, a logo made of paths) has no Word equivalent, so its part of the page
is kept as a picture. Anything that isn't clearly one of the two is ignored and its text flows as
ordinary text.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field

from worker.pdfword.model import Item, Page, Shape

MAX_TABLE_CELLS = 3000
MAX_RULES = 6000       # per page: beyond this it's a technical drawing, not a set of tables
_SNAP = 2.5            # points: how far apart two edges can be and still be the same edge


@dataclass
class Grid:
    """A ruled table found on a page."""

    xs: list[float]
    ys: list[float]
    # (row, column) of each cell's top left corner -> (row span, column span)
    cells: dict[tuple[int, int], tuple[int, int]] = field(default_factory=dict)
    shades: dict[tuple[int, int], str] = field(default_factory=dict)
    bordered: bool = True
    # In a table without borders: which of the row edges in ys had a line drawn along them.
    ruled: set[int] = field(default_factory=set)

    @property
    def box(self):
        return self.xs[0], self.ys[0], self.xs[-1], self.ys[-1]


class _Groups:
    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def join(self, a, b):
        self.parent[self.find(a)] = self.find(b)


def _merge(segments):
    """(position, start, end) pieces of the same line, joined."""
    out: list[list[float]] = []
    for position, start, end in sorted(segments):
        for line in reversed(out[-60:]):
            if abs(line[0] - position) <= 1.5 and start <= line[2] + 2 and end >= line[1] - 2:
                line[1], line[2] = min(line[1], start), max(line[2], end)
                break
        else:
            out.append([position, start, end])
    return out


def _edges(values):
    out: list[float] = []
    for value in sorted(values):
        if not out or value - out[-1] > _SNAP:
            out.append(value)
    return out


def _inside(item: Item, box) -> bool:
    x0, y0, x1, y1 = box
    return x0 - 1 <= item.x + item.width / 2 <= x1 + 1 and y0 - 1 <= item.baseline - 0.3 * item.size <= y1 + 1


def _covered(lines, position, start, end) -> bool:
    """Is most of the stretch from start to end drawn along this position?"""
    total = 0.0
    for p, a, b in lines:
        if abs(p - position) <= _SNAP:
            total += max(0.0, min(b, end) - max(a, start))
    return total >= 0.6 * (end - start)


def _cell_fills(page: Page) -> list[Shape]:
    """Shaded boxes that sit edge to edge with another of the same height or width: the cells of a
    table that is drawn with colour instead of lines."""
    boxes = [s for s in page.shapes
             if s.fill and not s.curved and not s.diagonal and s.x1 - s.x0 > 12 and 7 < s.y1 - s.y0 < 0.5 * page.height
             and s.x1 - s.x0 < 0.95 * page.width]
    if len(boxes) > MAX_TABLE_CELLS:
        return []
    chosen: set[int] = set()
    for start, end, other in (("x0", "x1", ("y0", "y1")), ("y0", "y1", ("x0", "x1"))):
        rows: dict[tuple, list] = {}
        for k, s in enumerate(boxes):
            rows.setdefault(tuple(round(getattr(s, side) / 2) for side in other), []).append(k)
        for row in rows.values():
            row.sort(key=lambda k: getattr(boxes[k], start))
            for a, b in zip(row, row[1:]):
                if -1.5 <= getattr(boxes[b], start) - getattr(boxes[a], end) <= 2.5:
                    chosen |= {a, b}
    return [boxes[k] for k in sorted(chosen)]


def _without_stripes(rules: list) -> list:
    """A gradient (a data bar, a shaded box) is painted as many hairlines side by side. Those are
    not ruling lines."""
    groups: dict[tuple, list] = {}
    for x0, y0, x1, y1 in rules:
        tall = y1 - y0 > x1 - x0
        key = (tall, round(y0), round(y1)) if tall else (tall, round(x0), round(x1))
        groups.setdefault(key, []).append((x0 if tall else y0, (x0, y0, x1, y1)))
    kept = []
    for members in groups.values():
        members.sort()
        run = [members[0]]
        for member in members[1:] + [None]:
            if member and member[0] - run[-1][0] < 2.5:
                run.append(member)
                continue
            if len(run) < 6 or run[-1][0] - run[0][0] <= 4:
                kept += [rule for _, rule in run]
            run = [member]
    return kept


def find_tables(page: Page) -> list[Grid]:
    level, upright = [], []
    drawn = _without_stripes([rule for shape in page.shapes for rule in shape.rules])
    for x0, y0, x1, y1 in drawn:
        if x1 - x0 >= y1 - y0:
            level.append(((y0 + y1) / 2, x0, x1))
        else:
            upright.append(((x0 + x1) / 2, y0, y1))
    for s in _cell_fills(page):
        level += [(s.y0, s.x0, s.x1), (s.y1, s.x0, s.x1)]
        upright += [(s.x0, s.y0, s.y1), (s.x1, s.y0, s.y1)]
    if len(level) + len(upright) > MAX_RULES or not level or not upright:
        return []
    level, upright = _merge(level), _merge(upright)

    groups = _Groups(len(level) + len(upright))
    for i, (y, x0, x1) in enumerate(level):
        for j, (x, y0, y1) in enumerate(upright):
            if x0 - _SNAP <= x <= x1 + _SNAP and y0 - _SNAP <= y <= y1 + _SNAP:
                groups.join(i, len(level) + j)
    members: dict[int, tuple[list, list]] = {}
    for i, line in enumerate(level):
        members.setdefault(groups.find(i), ([], []))[0].append(line)
    for j, line in enumerate(upright):
        members.setdefault(groups.find(len(level) + j), ([], []))[1].append(line)

    tables = []
    for flat, tall in members.values():
        if not flat or not tall:
            continue
        ys = _edges([line[0] for line in flat])
        xs = _edges([line[0] for line in tall])
        rows, cols = len(ys) - 1, len(xs) - 1
        if rows < 1 or cols < 2 or (rows < 2 and cols < 3) or rows * cols > MAX_TABLE_CELLS:
            continue
        grid = Grid(xs, ys)
        grid.bordered = any(xs[0] - _SNAP <= (a + c) / 2 <= xs[-1] + _SNAP and ys[0] - _SNAP <= (b + d) / 2 <= ys[-1] + _SNAP
                            for a, b, c, d in drawn)
        _cells(grid, flat, tall)
        if _looks_like_table(grid, page):
            _shades(grid, page.shapes)
            tables.append(grid)
    return tables


def _cells(grid: Grid, flat, tall) -> None:
    """Join grid squares that have no border between them into merged cells."""
    rows, cols = len(grid.ys) - 1, len(grid.xs) - 1
    groups = _Groups(rows * cols)
    for r in range(rows):
        for col in range(cols):
            if col + 1 < cols and not _covered(tall, grid.xs[col + 1], grid.ys[r], grid.ys[r + 1]):
                groups.join(r * cols + col, r * cols + col + 1)
            if r + 1 < rows and not _covered(flat, grid.ys[r + 1], grid.xs[col], grid.xs[col + 1]):
                groups.join(r * cols + col, (r + 1) * cols + col)
    merged: dict[int, list[tuple[int, int]]] = {}
    for r in range(rows):
        for col in range(cols):
            merged.setdefault(groups.find(r * cols + col), []).append((r, col))
    for squares in merged.values():
        r0, c0 = min(s[0] for s in squares), min(s[1] for s in squares)
        height = max(s[0] for s in squares) - r0 + 1
        width = max(s[1] for s in squares) - c0 + 1
        if height * width == len(squares):
            grid.cells[(r0, c0)] = (height, width)
        else:  # Word has no L-shaped cells
            for square in squares:
                grid.cells[square] = (1, 1)


def _looks_like_table(grid: Grid, page: Page) -> bool:
    """A chart with gridlines is a grid too. It gives itself away by curves, slopes and bars."""
    x0, y0, x1, y1 = grid.box
    for shape in page.shapes:
        if shape.x1 < x0 + _SNAP or shape.x0 > x1 - _SNAP or shape.y1 < y0 + _SNAP or shape.y0 > y1 - _SNAP:
            continue
        if shape.diagonal or shape.curved > 8:
            return False
        w, h = shape.x1 - shape.x0, shape.y1 - shape.y0
        if shape.fill and w > 4 and h > 4 and not shape.curved:
            # Cell shading starts and ends on the grid. A bar doesn't.
            on_grid = sum(any(abs(v - edge) <= 4 for edge in edges)
                          for v, edges in ((shape.x0, grid.xs), (shape.x1, grid.xs), (shape.y0, grid.ys), (shape.y1, grid.ys)))
            if on_grid < 3:
                return False
    items = [i for i in page.items if _inside(i, grid.box)]
    filled = 0
    for (r, col), (height, width) in grid.cells.items():
        box = (grid.xs[col], grid.ys[r], grid.xs[col + width], grid.ys[r + height])
        filled += any(_inside(i, box) for i in items)
    if grid.bordered:
        return filled >= max(1, 0.15 * len(grid.cells))
    fills = _cell_fills(page)
    # Colour alone is weaker evidence: it must be mostly filled in, and not highlighting a part of
    # something wider.
    beside = any(y0 < i.baseline - 0.3 * i.size < y1 and not _inside(i, grid.box)
                 and i.right > x0 - 80 and i.x < x1 + 80
                 and not any(_inside(i, (s.x0, s.y0, s.x1, s.y1)) for s in fills) for i in page.items)
    return len(grid.ys) > 2 and filled >= 0.5 * len(grid.cells) and not beside


def _shades(grid: Grid, shapes: list[Shape]) -> None:
    for (r, col), (height, width) in grid.cells.items():
        cx0, cy0, cx1, cy1 = grid.xs[col], grid.ys[r], grid.xs[col + width], grid.ys[r + height]
        area = (cx1 - cx0) * (cy1 - cy0)
        for shape in shapes:
            if not shape.fill:
                continue
            w = min(shape.x1, cx1) - max(shape.x0, cx0)
            h = min(shape.y1, cy1) - max(shape.y0, cy0)
            if w > 0 and h > 0 and w * h >= 0.8 * area:
                grid.shades[(r, col)] = shape.fill  # the last one painted is the one seen


# ------------------------------------------------------------------------------- unruled tables

_LIST_MARK = re.compile(r"^(?:[•●○◦▪▫■□‣⁃∙·\-–—*➢►▶✓✔→\ue000-\uf8ff]|\(?(?:\d{1,3}|[a-zA-Z]|[ivx]{1,5})[.)])$")
_EQUATION = re.compile(r"^\(\d+(?:\.\d+)*[a-z]?\)$")
_MONOSPACE = re.compile(r"mono|courier|consol|typewriter|menlo|source code", re.IGNORECASE)


def _text_columns(items: list[Item], width: float) -> float | None:
    """Where the gutter is, on a page of running text set in two columns."""
    if not items:
        return None
    for x in sorted({round(width * f / 100) for f in range(40, 61)}, key=lambda x: abs(x - width / 2)):
        left = [i for i in items if i.right <= x]
        right = [i for i in items if i.x >= x]
        if len(items) - len(left) - len(right) > 0.06 * len(items):
            continue
        # Running text: many lines that fill their side.
        if all(sum(i.width >= 0.6 * (max(j.right for j in side) - min(j.x for j in side)) and len(i.text) >= 30
                   for i in side) >= 8 for side in (left, right) if side) and left and right:
            return x
    return None


@dataclass
class _Row:
    items: list
    top: float
    bottom: float
    first: float    # baseline of its first line


def _river(size: float) -> float:
    """The least white space that keeps two columns apart."""
    return max(4.0, 0.45 * size)


def _visual_rows(items: list[Item]) -> list[_Row]:
    """Items that stand side by side, including a cell centred against two lines of its neighbour."""
    rows: list[_Row] = []
    for item in sorted(items, key=lambda i: i.baseline):
        top, bottom = item.baseline - 0.75 * item.size, item.baseline + 0.2 * item.size
        row = rows[-1] if rows else None
        if row and top < row.bottom and item.baseline - row.first <= 3.5 * item.size:
            row.items.append(item)
            row.bottom = max(row.bottom, bottom)
        else:
            rows.append(_Row([item], top, bottom, item.baseline))
    return rows


def _column_spans(items: list[Item], gap: float) -> list[list[float]]:
    spans: list[list[float]] = []
    for item in sorted(items, key=lambda i: i.x):
        if spans and item.x < spans[-1][1] + gap:
            spans[-1][1] = max(spans[-1][1], item.right)
        else:
            spans.append([item.x, item.right])
    return spans


def _holding(spans, item) -> int | None:
    return next((k for k, (a, b) in enumerate(spans) if a - 0.5 <= item.x and item.right <= b + 0.5), None)


def _joins_cells(rows: list[_Row], spans: list[list[float]], wider: list[list[float]], size: float) -> bool:
    """Would two columns that some row has both filled have to become one? Words spread apart by
    justification stand closer together than cells do, and don't count."""
    for a, b in wider:
        inside = {k for k, (x0, x1) in enumerate(spans) if a - 0.5 <= x0 and x1 <= b + 0.5}
        for row in rows:
            held = sorted((i for i in row.items if _holding(spans, i) in inside), key=lambda i: i.x)
            for one, two in zip(held, held[1:]):
                if two.x - one.right >= 0.9 * size and _holding(spans, one) != _holding(spans, two):
                    return True
    return False


@dataclass
class _Piece:
    """What one row puts in one column, on its first line."""

    x: float
    right: float
    text: str


def _pieces(rows: list[_Row], span) -> list[_Piece]:
    out = []
    for row in rows:
        inside = sorted((i for i in row.items if _holding([span], i) == 0), key=lambda i: i.baseline)
        if not inside:
            continue
        line = sorted((i for i in inside if i.baseline - inside[0].baseline <= 0.3 * i.size), key=lambda i: i.x)
        out.append(_Piece(line[0].x, max(i.right for i in line), " ".join(i.text.strip() for i in line)))
    return out


def _shared_side(cells: list[_Piece]) -> str | None:
    """What a column's cells share: a left edge, a right edge or a middle. Its heading may be set
    differently. None means they share nothing, so this is no column."""
    body = cells[1:] if len(cells) > 3 else cells
    shared = []
    for side, place, slack in (("left", lambda i: i.x, 2.5), ("right", lambda i: i.right, 2.5),
                               ("middle", lambda i: (i.x + i.right) / 2, 3.0)):
        values = sorted(place(i) for i in body)
        middle = values[len(values) // 2]
        if sum(abs(v - middle) <= slack for v in values) >= 0.7 * len(values):
            # Figures of one width share every edge: the heading over them settles it.
            if len(body) < len(cells) and abs(place(cells[0]) - middle) <= slack:
                return side
            shared.append(side)
    if shared:
        return shared[0]
    return "left" if len(body) < 3 else None  # too few to tell


def _unruled_grid(rows: list[_Row], page: Page) -> Grid | None:
    """The block of rows as a table, if that is what it is."""
    items = [i for row in rows for i in row.items]
    size = sorted(i.size for i in items)[len(items) // 2]
    spans = _column_spans(items, _river(size))
    used = [{r for r, row in enumerate(rows) for i in row.items if _holding([span], i) == 0} for span in spans]
    # A heading that doesn't quite sit over its numbers: neighbours never filled together are one.
    k = 0
    while k + 1 < len(spans):
        if not used[k] & used[k + 1] and spans[k + 1][0] - spans[k][1] < 3 * size:
            spans[k] = [spans[k][0], spans.pop(k + 1)[1]]
            used[k] |= used.pop(k + 1)
        else:
            k += 1
    # Cells stand further apart than words. Where the usual gap is a word's, it is one column.
    k = 0
    while k + 1 < len(spans):
        gaps = []
        for row in rows:
            before = [i.right for i in row.items if _holding([spans[k]], i) == 0]
            after = [i.x for i in row.items if _holding([spans[k + 1]], i) == 0]
            if before and after:
                gaps.append(min(after) - max(before))
        if gaps and sorted(gaps)[len(gaps) // 2] <= 1.02 * size:
            spans[k] = [spans[k][0], spans.pop(k + 1)[1]]
        else:
            k += 1
    if not 2 <= len(spans) <= 16 or len(rows) * len(spans) > MAX_TABLE_CELLS:
        return None
    filled = [len({_holding(spans, i) for i in row.items}) for row in rows]
    if sum(n > 1 for n in filled) < 3:
        return None
    columns = [_pieces(rows, span) for span in spans]
    sides = [_shared_side(cells) for cells in columns]
    if None in sides:
        return None
    if all(_LIST_MARK.match(c.text) for c in columns[0]) or any("...." in i.text or ". . ." in i.text for i in items):
        return None  # a list, or a table of contents
    if all(_EQUATION.match(c.text) for c in columns[-1]):
        return None  # numbered equations
    if sum(bool(_MONOSPACE.search(i.font.family or "")) for i in items) >= 0.8 * len(items):
        return None  # code or a terminal listing, where the spacing is the layout
    lengths = [sorted(len(i.text) for i in cells)[len(cells) // 2] for cells in columns]
    full = [sum(c.right - c.x >= 0.8 * (b - a) for c in cells) >= 0.6 * len(cells)
            for cells, (a, b) in zip(columns, spans)]
    if min(lengths) > (25 if len(spans) == 2 else 30) or (min(lengths) >= 18 and all(full)):
        return None  # text set in columns, not a table

    pad = min(5.0, min(b[0] - a[1] for a, b in zip(spans, spans[1:])) / 2)
    # A border stands close to the edge that the text beside it is aligned to, so it stays put.
    xs = [spans[0][0] - pad]
    for (a, b), before, after in zip(zip(spans, spans[1:]), sides, sides[1:]):
        if after == "left" and before != "right":
            xs.append(b[0] - pad)
        elif before == "right" and after != "left":
            xs.append(a[1] + pad)
        else:
            xs.append((a[1] + b[0]) / 2)
    xs.append(spans[-1][1] + pad)
    ys = [rows[0].top - 0.25 * size]
    ys += [(above.bottom + below.top) / 2 for above, below in zip(rows, rows[1:])]
    ys.append(rows[-1].bottom + 0.3 * size)

    # Where the cells are painted, the paint says where their edges are.
    fills = [s for s in _cell_fills(page) if any(_inside(i, (s.x0, s.y0, s.x1, s.y1)) for i in items)]
    if fills:
        for k in range(1, len(spans)):
            xs[k] = next((s.x0 for s in fills if spans[k - 1][1] - 1 <= s.x0 <= spans[k][0] + 1), xs[k])
        for k in range(1, len(rows)):
            ys[k] = next((s.y0 for s in fills if rows[k - 1].bottom - 2 <= s.y0 <= rows[k].top + 2), ys[k])
        xs[0], xs[-1] = min(xs[0], *(s.x0 for s in fills)), max(xs[-1], *(s.x1 for s in fills))
        ys[0], ys[-1] = min(ys[0], *(s.y0 for s in fills)), max(ys[-1], *(s.y1 for s in fills))

    # Rules drawn across the table are kept, and say where its outer edges really are.
    ruled = set()
    level = [((y0 + y1) / 2, x0, x1) for shape in page.shapes for x0, y0, x1, y1 in shape.rules if y1 - y0 <= 2]
    # Some writers draw one line across the table, others a piece under each cell.
    for y, x0, x1 in _merge(level) if len(level) <= MAX_RULES else []:
        if min(x1, xs[-1]) - max(x0, xs[0]) < 0.6 * (xs[-1] - xs[0]):
            continue
        k = min(range(len(ys)), key=lambda k: abs(ys[k] - y))
        if abs(ys[k] - y) <= 1.2 * size:
            ruled.add(k)
            if k in (0, len(ys) - 1):
                ys[k] = y
    grid = Grid(xs, ys, bordered=False, ruled=ruled)
    grid.cells = {(r, c): (1, 1) for r in range(len(rows)) for c in range(len(spans))}
    _shades(grid, page.shapes)
    return grid


def aligned_tables(page: Page, ruled: list[Grid], skip: set[int]) -> list[Grid]:
    """Tables drawn without borders, found by their words standing in columns. `skip` holds the
    ids of items that are running headers or footers."""
    items = [i for i in page.items if i.text.strip() and id(i) not in skip
             and not any(_inside(i, g.box) for g in ruled)]
    gutter = _text_columns(items, page.width)
    if gutter is None:
        return _tables_among(page, items)
    # A table in one column of a two column page stands beside the other column's text.
    return (_tables_among(page, [i for i in items if i.right <= gutter])
            + _tables_among(page, [i for i in items if i.x >= gutter]))


def _tables_among(page: Page, items: list[Item]) -> list[Grid]:
    rows = _visual_rows(items)
    tables, start = [], 0
    while start < len(rows):
        size = max(i.size for i in rows[start].items)
        spans = _column_spans(rows[start].items, _river(size))
        if len(spans) < 2:
            start += 1
            continue
        block = [rows[start]]
        end = start + 1
        while end < len(rows):
            row = rows[end]
            gap = row.top - block[-1].bottom
            if gap > 2.2 * size:
                break
            everything = [i for r in block for i in r.items] + row.items
            wider = _column_spans(everything, _river(size))
            if len(wider) < 2 or _joins_cells(block, spans, wider, size):
                break
            if len(_column_spans(row.items, _river(size))) == 1:
                # One piece on its own: either the next line of a wrapped cell, or the text after.
                column = next((k for k, (a, b) in enumerate(spans)
                               if all(a - 2 <= i.x < b for i in row.items)), None)
                above = [i for i in block[-1].items if column is not None and _holding(spans, i) == column]
                width = spans[column][1] - spans[column][0] if column is not None else 0
                if (gap <= 0.6 * size and above and max(i.right for i in above) >= spans[column][1] - 0.3 * width):
                    last = block[-1]
                    block[-1] = _Row(last.items + row.items, last.top, row.bottom, last.first)
                    end += 1
                    continue
                if gap > 0.9 * size or column is None:
                    break
            block.append(row)
            spans = wider
            end += 1
        while block and len(_column_spans(block[-1].items, _river(size))) == 1 and len(block) > 3:
            block.pop()
            end -= 1
        grid = _unruled_grid(block, page)
        if grid:
            tables.append(grid)
            start = end
        else:
            start += 1
    return tables


# ------------------------------------------------------------------------------------- decorations

def sheet_grid(page: Page) -> Grid | None:
    """A page of short values lined up in rows and columns without any ruling, such as a
    spreadsheet printed without gridlines, read as a table without borders."""
    items = [i for i in page.items if i.text.strip()]
    if len(items) < 9 or sorted(len(i.text) for i in items)[len(items) // 2] > 14:
        return None
    rows: list[list] = []
    for item in sorted(items, key=lambda i: i.baseline):
        if rows and item.baseline - rows[-1][-1].baseline <= 0.25 * item.size:
            rows[-1].append(item)
        else:
            rows.append([item])
    columns: list[list[float]] = []
    for item in sorted(items, key=lambda i: i.x):
        if columns and item.x <= columns[-1][1] + 1:
            columns[-1][1] = max(columns[-1][1], item.right)
        else:
            columns.append([item.x, item.right])
    # A left aligned heading over right aligned numbers is one column, not two: neighbours that
    # never both hold something in one row belong together.
    used = [{r for r, row in enumerate(rows) for i in row if a - 0.5 <= i.x <= b} for a, b in columns]
    k = 0
    while k + 1 < len(columns):
        if not used[k] & used[k + 1] and columns[k + 1][0] - columns[k][1] < 3 * items[0].size:
            columns[k] = [columns[k][0], columns.pop(k + 1)[1]]
            used[k] |= used.pop(k + 1)
        else:
            k += 1
    # Justified text set in columns also comes as short pieces, one per word: what counts is how
    # much each cell would hold.
    cells = sorted(len(" ".join(i.text for i in row if a - 0.5 <= i.x <= b)) for row in rows for a, b in columns
                   if any(a - 0.5 <= i.x <= b for i in row))
    if cells[len(cells) // 2] > 14:
        return None
    shared = sum(len(row) for row in rows if len(row) >= 3)
    if len(rows) < 3 or not 3 <= len(columns) <= 40 or shared < 0.6 * len(items):
        return None
    if len(rows) * len(columns) > MAX_TABLE_CELLS:
        return None
    xs = [columns[0][0] - 1] + [(a[1] + b[0]) / 2 for a, b in zip(columns, columns[1:])] + [columns[-1][1] + 2]
    ys = [rows[0][0].baseline - rows[0][0].size]
    for above, below in zip(rows, rows[1:]):
        ys.append((above[0].baseline + 0.3 * above[0].size + below[0].baseline - below[0].size) / 2)
    ys.append(rows[-1][0].baseline + 0.35 * rows[-1][0].size)
    grid = Grid(xs, ys, bordered=False)
    grid.cells = {(r, c): (1, 1) for r in range(len(rows)) for c in range(len(columns))}
    _shades(grid, page.shapes)
    return grid


def take_bullets(page: Page) -> None:
    """Some writers (browsers among them) draw list bullets as little shapes rather than characters.
    Turn each one back into a character, or the list arrives without its bullets."""
    used = set()
    by_line = sorted(page.items, key=lambda i: i.baseline)
    baselines = [i.baseline for i in by_line]
    added = []
    for k, shape in enumerate(page.shapes):
        w, h = shape.x1 - shape.x0, shape.y1 - shape.y0
        if not (1.5 <= w <= 8 and 1.5 <= h <= 8 and abs(w - h) <= 1.2) or shape.diagonal:
            continue
        middle = (shape.y0 + shape.y1) / 2
        near = by_line[bisect.bisect_left(baselines, middle - 2): bisect.bisect_right(baselines, middle + 14)]
        on_line = [i for i in near if i.baseline - 0.8 * i.size <= middle <= i.baseline - 0.05 * i.size]
        following = [i for i in on_line if shape.x1 + 1 <= i.x <= shape.x1 + 25]
        if not following or any(i.x < shape.x1 and i.right > shape.x0 - 25 for i in on_line):
            continue  # nothing to its right, or something just before it: not a list marker
        item = min(following, key=lambda i: i.x)
        if h > 0.6 * item.size or id(item) in used:
            continue
        used.add(id(item))
        char = ("•" if shape.fill else "◦") if shape.curved else ("▪" if shape.fill else "☐")
        bullet = Item(char, shape.x0, item.baseline, w, item.size, item.font, item.color, offsets=[shape.x0])
        added.append((id(item), bullet, k))
    if not added:
        return
    before = {key: bullet for key, bullet, _k in added}
    page.items = [piece for item in page.items for piece in ((before[id(item)], item) if id(item) in before else (item,))]
    gone = {k for _key, _bullet, k in added}
    page.shapes = [s for k, s in enumerate(page.shapes) if k not in gone]


def mark_underlines(page: Page) -> None:
    """A thin line hugging the underside of some text is an underline, not part of a border."""
    level, upright = [], []
    for shape in page.shapes:
        for x0, y0, x1, y1 in shape.rules:
            (level if x1 - x0 >= y1 - y0 else upright).append((x0, y0, x1, y1))
    if not level or len(level) + len(upright) > MAX_RULES:
        return
    # A line that meets an upright one belongs to a box or a table.
    free = [(y0, x0, x1) for x0, y0, x1, _y1 in level
            if not any(x0 - _SNAP <= x <= x1 + _SNAP and top - _SNAP <= y0 <= bottom + _SNAP
                       for x, top, _x, bottom in upright)]
    # A line much longer than the words over it is a separator or the rule of a table.
    free = [(y, x0, x1) for y, x0, x1 in free
            if sum(max(0.0, min(x1, i.right) - max(x0, i.x)) for i in page.items
                   if 0.3 <= y - i.baseline <= 0.22 * i.size + 1) >= 0.7 * (x1 - x0)]
    free.sort()
    heights = [f[0] for f in free]
    items: list[Item] = []
    for item in page.items:
        lines = free[bisect.bisect_left(heights, item.baseline + 0.3):
                     bisect.bisect_right(heights, item.baseline + 0.22 * item.size + 1)]
        spans = [(x0, x1) for _y, x0, x1 in lines if x1 > item.x + 2 and x0 < item.right - 2]
        if not spans or not item.offsets:
            items.append(item)
            continue
        # Cut the item where the underlining starts and stops.
        flags = []
        for k, left in enumerate(item.offsets):
            right = item.offsets[k + 1] if k + 1 < len(item.offsets) else item.right
            flags.append(any(x0 <= (left + right) / 2 <= x1 for x0, x1 in spans))
        start = 0
        for k in range(1, len(flags) + 1):
            if k == len(flags) or flags[k] != flags[start]:
                end = item.offsets[k] if k < len(flags) else item.right
                items.append(Item(item.text[start:k], item.offsets[start], item.baseline,
                                  max(0.0, end - item.offsets[start]), item.size, item.font, item.color, item.rtl,
                                  item.space_before if start == 0 else False, item.offsets[start:k], flags[start]))
                start = k
    page.items = items


# ------------------------------------------------------------------------------------- drawings

def _with_legend(box, page: Page):
    """Take in a chart's legend: little coloured keys beside or under it, each with its name."""
    x0, y0, x1, y1 = box
    grown = list(box)
    for s in page.shapes:
        w, h = s.x1 - s.x0, s.y1 - s.y0
        if not (w <= 30 and h <= 18 and (s.fill or (s.stroked and w > 3 * h))):
            continue
        middle = (s.y0 + s.y1) / 2
        beside = x1 - 2 < s.x0 < x1 + 140 and y0 < middle < y1
        below = y1 - 2 < middle < y1 + 40 and x0 - 20 < s.x0 < x1
        if not (beside or below):
            continue
        if any(i.x < s.x0 and -2 < s.x0 - i.right < 4 and i.baseline - i.size < middle < i.baseline + 2 and len(i.text) > 20
               for i in page.items):
            continue  # in the middle of a sentence
        names = [i for i in page.items
                 if len(i.text) <= 40 and 0 <= i.x - s.x1 <= 14 and i.baseline - i.size < middle < i.baseline + 2]
        for item in names:
            grown = [min(grown[0], s.x0 - 2), min(grown[1], item.baseline - item.size),
                     max(grown[2], item.right + 2), max(grown[3], item.baseline + 0.3 * item.size)]
    return tuple(grown)


def find_drawings(page: Page, tables: list[Grid]) -> list[tuple[float, float, float, float]]:
    """Boxes to keep as pictures: clusters of paths that can only be a chart, diagram or logo."""
    def in_table(s):
        return any(s.x0 >= t.xs[0] - 3 and s.x1 <= t.xs[-1] + 3 and s.y0 >= t.ys[0] - 3 and s.y1 <= t.ys[-1] + 3 for t in tables)

    shapes = [s for s in page.shapes
              if not in_table(s)
              # A box the size of the page is a background or a frame, not part of a drawing.
              and not (s.x1 - s.x0 > 0.95 * page.width and s.y1 - s.y0 > 0.9 * page.height)]
    if not shapes or len(shapes) > MAX_RULES:
        return []
    shapes.sort(key=lambda s: s.y0)
    groups = _Groups(len(shapes))
    for i, a in enumerate(shapes):
        for j in range(i + 1, len(shapes)):
            b = shapes[j]
            if b.y0 > a.y1 + 8:
                break
            if b.x0 <= a.x1 + 8 and b.x1 >= a.x0 - 8:
                groups.join(i, j)
    clusters: dict[int, list[Shape]] = {}
    for i, shape in enumerate(shapes):
        clusters.setdefault(groups.find(i), []).append(shape)

    page_chars = sum(len(i.text) for i in page.items)
    boxes = []
    for cluster in clusters.values():
        x0, y0 = min(s.x0 for s in cluster), min(s.y0 for s in cluster)
        x1, y1 = max(s.x1 for s in cluster), max(s.y1 for s in cluster)
        if x1 - x0 < 40 or y1 - y0 < 40:
            continue
        gridlines = sum(1 for s in cluster for r in s.rules if r[2] - r[0] > 0.6 * (x1 - x0))
        text = [i for i in page.items if _inside(i, (x0, y0, x1, y1))]

        def empty(s, text=text):
            return not any(_inside(i, (s.x0, s.y0, s.x1, s.y1)) for i in text)

        # Shapes with words on them are backgrounds (call-outs, shaded rows), so they don't count.
        graphics = sum(1 for s in cluster
                       if (s.diagonal or s.curved or (s.fill and min(s.x1 - s.x0, s.y1 - s.y0) > 2.5 and empty(s))))
        slopes = sum(s.diagonal + s.curved for s in cluster)
        if graphics < 3 and slopes < 5 and not (graphics and gridlines >= 4):
            continue
        chars = sum(len(i.text) for i in text)
        # Running prose means this is text with decoration around it, whatever the decoration is.
        if any(len(i.text) > 40 for i in text) or chars > max(150, (x1 - x0) * (y1 - y0) / 300):
            continue
        if page_chars > 200 and chars > 0.6 * page_chars:
            continue
        # Take in the labels sitting just outside: axis values, a legend.
        grown = [x0, y0, x1, y1]
        for item in page.items:
            reach = 1.8 * item.size
            if (len(item.text) <= 24 and item.right > x0 - reach and item.x < x1 + reach
                    and item.baseline > y0 - reach and item.baseline - item.size < y1 + reach):
                grown = [min(grown[0], item.x), min(grown[1], item.baseline - item.size),
                         max(grown[2], item.right), max(grown[3], item.baseline + 0.3 * item.size)]
        boxes.append((grown[0] - 2, grown[1] - 2, grown[2] + 2, grown[3] + 2))

    boxes = [_with_legend(box, page) for box in boxes]

    # Boxes that overlap are one drawing.
    merged: list[tuple] = []
    for box in sorted(boxes, key=lambda b: b[1]):
        for k, other in enumerate(merged):
            if box[0] < other[2] and box[2] > other[0] and box[1] < other[3] and box[3] > other[1]:
                merged[k] = (min(box[0], other[0]), min(box[1], other[1]), max(box[2], other[2]), max(box[3], other[3]))
                break
        else:
            merged.append(box)
    return merged
