"""What the lines and boxes on a page amount to: tables with ruled borders, and drawings.

A drawing (a chart, a diagram, a logo made of paths) has no Word equivalent, so its part of the page
is kept as a picture. Anything that isn't clearly one of the two is ignored and its text flows as
ordinary text.
"""

from __future__ import annotations

import bisect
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
