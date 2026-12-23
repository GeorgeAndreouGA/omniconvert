"""What passes between the three steps: extract (PDFium) -> layout -> docx.

All lengths are in points, measured from the top-left corner of the page as it is displayed.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Font:
    family: str | None = None
    bold: bool = False
    italic: bool = False


@dataclass
class Item:
    """A stretch of text on one line in one style."""

    text: str
    x: float
    baseline: float
    width: float
    size: float
    font: Font = Font()
    color: str | None = None
    rtl: bool = False
    space_before: bool = False
    # Left edge of each character, so a table can cut an item at a cell border.
    offsets: list[float] = field(default_factory=list)
    underline: bool = False

    @property
    def right(self) -> float:
        return self.x + self.width


@dataclass
class Picture:
    x: float
    top: float
    width: float
    height: float
    data: bytes
    ext: str  # "png" or "jpeg"
    digest: str


@dataclass
class Shape:
    """One painted path: its box, and what it looks like."""

    x0: float
    y0: float
    x1: float
    y1: float
    fill: str | None = None
    stroked: bool = False
    curved: int = 0      # Bezier segments
    diagonal: int = 0    # straight segments that are neither level nor upright
    # Level and upright segments, as (x0, y0, x1, y1): the material table borders are made of.
    rules: list[tuple[float, float, float, float]] = field(default_factory=list)


@dataclass
class Page:
    width: float
    height: float
    items: list[Item] = field(default_factory=list)
    images: list[Picture] = field(default_factory=list)
    shapes: list[Shape] = field(default_factory=list)
    rotated: int = 0  # characters set at an angle (watermarks, vertical labels), left out


# ---- the document ----

@dataclass
class Run:
    text: str
    bold: bool = False
    italic: bool = False
    size: float | None = None      # when it differs from the paragraph's
    family: str | None = None      # when it differs from the document's
    superscript: bool = False
    color: str | None = None
    field: str | None = None       # "PAGE" or "NUMPAGES"
    underline: bool = False


@dataclass
class Paragraph:
    runs: list[Run] = field(default_factory=list)
    heading: int = 0               # 1 to 3, or 0
    list_id: int = 0               # a numbered or bulleted list, or 0
    level: int = 0
    align: str = "left"            # left, center, right, both
    indent: float = 0.0
    first_line: float = 0.0
    size: float | None = None      # when it differs from the body size
    tabs: list[float] = field(default_factory=list)
    rtl: bool = False
    page_break: bool = False
    page: int = 0
    space_before: float | None = None  # when it differs from the style's
    space_after: float | None = None
    shade: str | None = None           # background colour


@dataclass
class Image:
    picture: Picture
    width: float
    height: float
    align: str = "left"
    indent: float = 0.0
    page_break: bool = False
    page: int = 0
    space_before: float | None = None


@dataclass
class Cell:
    paragraphs: list[Paragraph]
    width: float
    span: int = 1                  # columns
    merge: str | None = None       # "restart" or "continue", for cells spanning rows
    shade: str | None = None
    valign: str = "top"
    top_line: bool = False         # a rule drawn along this edge of an otherwise borderless table
    bottom_line: bool = False


@dataclass
class Table:
    columns: list[float]
    rows: list[list[Cell]]
    heights: list[float] = field(default_factory=list)
    indent: float = 0.0
    bordered: bool = True          # a table drawn only with shading has no visible lines
    page_break: bool = False
    page: int = 0
    margin: float = 4.0            # left and right padding inside each cell


@dataclass
class ListLevel:
    format: str                    # bullet, decimal, lowerLetter, upperLetter
    suffix: str                    # "." or ")" after a number, or the bullet itself
    start: int
    indent: float
    hanging: float


@dataclass
class ListDef:
    id: int
    levels: list[ListLevel]


@dataclass
class PageSetup:
    width: float = 595.0
    height: float = 842.0
    top: float = 72.0
    right: float = 72.0
    bottom: float = 72.0
    left: float = 72.0
    header_at: float = 36.0    # from the paper's edge
    footer_at: float = 36.0


@dataclass
class Document:
    blocks: list = field(default_factory=list)          # Paragraph, Image or Table
    lists: list[ListDef] = field(default_factory=list)
    pages: list[PageSetup] = field(default_factory=list)  # one per source page
    body_size: float = 11.0
    family: str | None = None
    line_spacing: float = 1.1                             # as a multiple of single
    space_after: float = 6.0
    list_space: float = 2.0
    headings: list[tuple[float, bool]] = field(default_factory=list)  # (size, bold) per level
    header: list = field(default_factory=list)            # Paragraph or Image
    footer: list = field(default_factory=list)
    title_page: bool = False                              # page one has no header or footer
    title: str | None = None
