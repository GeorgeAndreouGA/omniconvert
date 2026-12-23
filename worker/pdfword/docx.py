"""Write the rebuilt document as a plain Word file: flowing paragraphs, real heading styles, real lists
and tables, inline pictures. No text boxes, no frames and no fixed positions.

Word is strict about the order of elements, so everything here follows the order the schema lists.
"""

from __future__ import annotations

import re
import zipfile

from worker.pdfword.model import Document, Image, ListDef, PageSetup, Paragraph, Run, Table

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_HDR = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_NS = f'xmlns:w="{_W}" xmlns:r="{_R}" xmlns:wp="{_WP}" xmlns:a="{_A}" xmlns:pic="{_PIC}"'
_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml."

# Characters XML 1.0 does not allow (control characters, lone surrogates, U+FFFE/F).
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _text(s: str) -> str:
    return _NOT_XML.sub("", s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _attr(s: str) -> str:
    return _text(s).replace('"', "&quot;")


def _twips(pt: float) -> int:
    return round(pt * 20)


def _emu(pt: float) -> int:
    return round(pt * 12700)


def _half_points(pt: float) -> int:
    return max(2, round(pt * 2))


def _fonts(family: str) -> str:
    v = _attr(family)
    return f'<w:rFonts w:ascii="{v}" w:hAnsi="{v}" w:eastAsia="{v}" w:cs="{v}"/>'


def _brightness(colour: str) -> float:
    return 0.299 * int(colour[:2], 16) + 0.587 * int(colour[2:4], 16) + 0.114 * int(colour[4:], 16)


def _spacing(before, after, extra="") -> str:
    attrs = "" if before is None else f' w:before="{_twips(before)}"'
    attrs += "" if after is None else f' w:after="{_twips(after)}"'
    return f"<w:spacing{attrs}{extra}/>"


class _Part:
    """One XML part with pictures of its own: the body, the header or the footer."""

    def __init__(self, writer: "_Writer"):
        self.writer = writer
        self.rels: list[tuple[str, str]] = []

    def picture(self, image: Image) -> str:
        rid = f"rIdImg{len(self.rels) + 1}"
        self.rels.append((rid, self.writer.media(image.picture)))
        self.writer.drawings += 1
        n = self.writer.drawings
        cx, cy = max(1, _emu(image.width)), max(1, _emu(image.height))
        return (
            f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/>'
            f'<wp:docPr id="{n}" name="Picture {n}"/><wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/>'
            f'</wp:cNvGraphicFramePr><a:graphic><a:graphicData uri="{_PIC}"><pic:pic><pic:nvPicPr>'
            f'<pic:cNvPr id="{n}" name="Picture {n}"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="{rid}"/>'
            '<a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/>'
            f'<a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic>'
            '</a:graphicData></a:graphic></wp:inline></w:drawing></w:r>'
        )


class _Writer:
    def __init__(self, doc: Document):
        self.doc = doc
        self.drawings = 0
        self.pictures: dict[str, tuple[str, bytes]] = {}  # digest -> (file name, bytes)

    def media(self, picture) -> str:
        if picture.digest not in self.pictures:
            self.pictures[picture.digest] = (f"image{len(self.pictures) + 1}.{picture.ext}", picture.data)
        return self.pictures[picture.digest][0]

    # ---- runs and paragraphs ----
    def run(self, r: Run, bold_by_style: bool, size: float | None, rtl: bool, background: str | None = None) -> str:
        props = ""
        if r.family:
            props += _fonts(r.family)
        if r.bold != bold_by_style:
            props += "<w:b/><w:bCs/>" if r.bold else '<w:b w:val="0"/><w:bCs w:val="0"/>'
        if r.italic:
            props += "<w:i/><w:iCs/>"
        # Pale text only makes sense on a dark background; on white paper it would vanish.
        if r.color and not (_brightness(r.color) > 200 and (background is None or _brightness(background) > 160)):
            props += f'<w:color w:val="{r.color}"/>'
        if r.size or size:
            half = _half_points(r.size or size)
            props += f'<w:sz w:val="{half}"/><w:szCs w:val="{half}"/>'
        if r.underline:
            props += '<w:u w:val="single"/>'
        if r.superscript:
            props += '<w:vertAlign w:val="superscript"/>'
        if rtl:
            props += "<w:rtl/>"
        props = f"<w:rPr>{props}</w:rPr>" if props else ""
        content = ""
        for k, part in enumerate(r.text.split("\t")):
            if k:
                content += "<w:tab/>"
            if part:
                content += f'<w:t xml:space="preserve">{_text(part)}</w:t>'
        if not content:
            return ""
        run = f"<w:r>{props}{content}</w:r>"
        return f'<w:fldSimple w:instr=" {r.field} ">{run}</w:fldSimple>' if r.field else run

    def paragraph(self, p: Paragraph, in_cell=False, section="", background: str | None = None) -> str:
        style = ""
        bold = False
        if p.heading:
            style = f'<w:pStyle w:val="Heading{p.heading}"/>'
            bold = self.doc.headings[min(p.heading, len(self.doc.headings)) - 1][1]
        elif p.list_id:
            style = '<w:pStyle w:val="ListParagraph"/>'
        pPr = style
        if p.page_break:
            pPr += "<w:pageBreakBefore/>"
        if p.list_id:
            pPr += f'<w:numPr><w:ilvl w:val="{p.level}"/><w:numId w:val="{p.list_id}"/></w:numPr>'
        if p.shade:
            pPr += f'<w:shd w:val="clear" w:color="auto" w:fill="{p.shade}"/>'
        if p.tabs:
            pPr += "<w:tabs>" + "".join(f'<w:tab w:val="left" w:pos="{_twips(t)}"/>' for t in p.tabs) + "</w:tabs>"
        if p.rtl:
            pPr += "<w:bidi/>"
        if in_cell:
            pPr += '<w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/>'
        elif p.space_before is not None or p.space_after is not None:
            pPr += _spacing(p.space_before, p.space_after)
        if not p.list_id and (p.indent or p.first_line):
            left = _twips(max(0.0, p.indent))
            extra = ""
            if p.first_line < 0:
                extra = f' w:hanging="{_twips(min(-p.first_line, max(0.0, p.indent)))}"'
            elif p.first_line > 0:
                extra = f' w:firstLine="{_twips(p.first_line)}"'
            pPr += f'<w:ind w:left="{left}"{extra}/>'
        # A right-to-left paragraph starts at the right by itself, so only centring and justifying say more.
        if p.align != "left" and not (p.rtl and p.align == "right"):
            pPr += f'<w:jc w:val="{p.align}"/>'
        pPr += section
        runs = "".join(self.run(r, bold, p.size, p.rtl, p.shade or background) for r in p.runs)
        return f"<w:p>{f'<w:pPr>{pPr}</w:pPr>' if pPr else ''}{runs}</w:p>"

    def image_paragraph(self, image: Image, part: _Part, section="") -> str:
        pPr = "<w:pageBreakBefore/>" if image.page_break else ""
        # Line spacing multiplies a picture's height too, so give it single spacing.
        pPr += _spacing(image.space_before, None, ' w:line="240" w:lineRule="auto"')
        if image.indent:
            pPr += f'<w:ind w:left="{_twips(image.indent)}"/>'
        if image.align != "left":
            pPr += f'<w:jc w:val="{image.align}"/>'
        return f"<w:p><w:pPr>{pPr}{section}</w:pPr>{part.picture(image)}</w:p>"

    def table(self, t: Table) -> str:
        if t.bordered:
            border = '<w:{0} w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        elif any(cell.shade for row in t.rows for cell in row):  # shaded cells are told apart by white lines
            border = '<w:{0} w:val="single" w:sz="4" w:space="0" w:color="FFFFFF"/>'
        else:
            border = '<w:{0} w:val="nil"/>'
        props = f'<w:tblW w:w="{_twips(sum(t.columns))}" w:type="dxa"/>'
        if t.indent > 1:
            props += f'<w:tblInd w:w="{_twips(t.indent)}" w:type="dxa"/>'
        props += "<w:tblBorders>" + "".join(
            border.format(side) for side in ("top", "left", "bottom", "right", "insideH", "insideV")) + "</w:tblBorders>"
        props += (f'<w:tblLayout w:type="fixed"/><w:tblCellMar><w:left w:w="{_twips(t.margin)}" w:type="dxa"/>'
                  f'<w:right w:w="{_twips(t.margin)}" w:type="dxa"/></w:tblCellMar>')
        grid = "".join(f'<w:gridCol w:w="{_twips(w)}"/>' for w in t.columns)
        rows = ""
        for row, height in zip(t.rows, t.heights):
            cells = ""
            for cell in row:
                tcPr = f'<w:tcW w:w="{_twips(cell.width)}" w:type="dxa"/>'
                if cell.span > 1:
                    tcPr += f'<w:gridSpan w:val="{cell.span}"/>'
                if cell.merge:
                    tcPr += f'<w:vMerge w:val="{cell.merge}"/>'
                rules = "".join(f'<w:{side} w:val="single" w:sz="6" w:space="0" w:color="auto"/>'
                                for side, drawn in (("top", cell.top_line), ("bottom", cell.bottom_line)) if drawn)
                if rules:
                    tcPr += f"<w:tcBorders>{rules}</w:tcBorders>"
                if cell.shade:
                    tcPr += f'<w:shd w:val="clear" w:color="auto" w:fill="{cell.shade}"/>'
                body = "".join(self.paragraph(p, in_cell=True, background=cell.shade) for p in cell.paragraphs) or (
                    '<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/></w:pPr></w:p>')
                if cell.valign != "top":
                    tcPr += f'<w:vAlign w:val="{cell.valign}"/>'
                cells += f"<w:tc><w:tcPr>{tcPr}</w:tcPr>{body}</w:tc>"
            rows += f'<w:tr><w:trPr><w:trHeight w:val="{_twips(height)}" w:hRule="atLeast"/></w:trPr>{cells}</w:tr>'
        return f"<w:tbl><w:tblPr>{props}</w:tblPr><w:tblGrid>{grid}</w:tblGrid>{rows}</w:tbl>"

    # ---- sections ----
    def section_properties(self, page: PageSetup, refs: str, title_page: bool) -> str:
        landscape = ' w:orient="landscape"' if page.width > page.height else ""
        return (
            f'<w:sectPr>{refs}<w:pgSz w:w="{_twips(page.width)}" w:h="{_twips(page.height)}"{landscape}/>'
            f'<w:pgMar w:top="{_twips(page.top)}" w:right="{_twips(page.right)}" w:bottom="{_twips(page.bottom)}" '
            f'w:left="{_twips(page.left)}" w:header="{_twips(page.header_at)}" '
            f'w:footer="{_twips(page.footer_at)}" w:gutter="0"/>{"<w:titlePg/>" if title_page else ""}</w:sectPr>'
        )

    def body(self, part: _Part, refs: str) -> str:
        pages = self.doc.pages or [PageSetup()]

        def size(n):
            return round(pages[n].width / 5), round(pages[n].height / 5)

        out: list[str] = []
        section_page = self.doc.blocks[0].page if self.doc.blocks else 0
        first_section = True
        previous_was_table = False
        for block in self.doc.blocks:
            if size(block.page) != size(section_page):
                # A change of paper size ends the section, which lives in a paragraph of its own.
                end = self.section_properties(pages[section_page], refs if first_section else "",
                                              self.doc.title_page and first_section)
                out.append(f"<w:p><w:pPr>{end}</w:pPr></w:p>")
                section_page, first_section, previous_was_table = block.page, False, False
                block.page_break = False
            if isinstance(block, Table):
                # Word runs two tables that touch into one.
                if block.page_break:
                    out.append("<w:p><w:pPr><w:pageBreakBefore/></w:pPr></w:p>")
                elif previous_was_table:
                    out.append("<w:p/>")
                out.append(self.table(block))
            elif isinstance(block, Image):
                out.append(self.image_paragraph(block, part))
            else:
                out.append(self.paragraph(block))
            previous_was_table = isinstance(block, Table)
        if previous_was_table or not out:
            out.append("<w:p/>")  # a body can't end with a table
        out.append(self.section_properties(pages[section_page], refs if first_section else "",
                                           self.doc.title_page and first_section))
        return "".join(out)

    # ---- the other parts ----
    def styles(self) -> str:
        doc = self.doc
        line = round(240 * doc.line_spacing)
        heading = ""
        for level in (1, 2, 3):
            size, bold = doc.headings[min(level, len(doc.headings)) - 1]
            heading += (
                f'<w:style w:type="paragraph" w:styleId="Heading{level}"><w:name w:val="heading {level}"/>'
                '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/>'
                f'<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="{360 if level == 1 else 240}" w:after="120"/>'
                f'<w:outlineLvl w:val="{level - 1}"/></w:pPr><w:rPr>{"<w:b/><w:bCs/>" if bold else ""}'
                f'<w:sz w:val="{_half_points(size)}"/><w:szCs w:val="{_half_points(size)}"/></w:rPr></w:style>')
        body = _half_points(doc.body_size)
        return (
            f'{_HDR}<w:styles xmlns:w="{_W}"><w:docDefaults><w:rPrDefault><w:rPr>{_fonts(doc.family or "Calibri")}'
            f'<w:sz w:val="{body}"/><w:szCs w:val="{body}"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
            f'<w:spacing w:after="{_twips(doc.space_after)}" w:line="{line}" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
            '</w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
            f'<w:qFormat/></w:style>{heading}'
            '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
            '<w:basedOn w:val="Normal"/><w:uiPriority w:val="34"/><w:qFormat/><w:pPr>'
            f'<w:spacing w:after="{_twips(doc.list_space)}"/></w:pPr></w:style><w:style w:type="character" w:default="1" '
            'w:styleId="DefaultParagraphFont"><w:name w:val="Default Paragraph Font"/><w:uiPriority w:val="1"/>'
            '<w:semiHidden/><w:unhideWhenUsed/></w:style></w:styles>'
        )

    def numbering(self) -> str:
        def level(i, lists: ListDef):
            if i < len(lists.levels):
                lvl = lists.levels[i]
                fmt, suffix, start, indent, hanging = lvl.format, lvl.suffix, lvl.start, lvl.indent, lvl.hanging
            else:  # levels the PDF didn't use still get a definition, one step further in each
                last = lists.levels[-1]
                fmt = "bullet" if last.format == "bullet" else "decimal"
                suffix = "•◦▪"[i % 3] if fmt == "bullet" else "."
                start, hanging = 1, 18.0
                indent = last.indent + 18 * (i - len(lists.levels) + 1)
            text = suffix if fmt == "bullet" else f"%{i + 1}{suffix}"
            return (
                f'<w:lvl w:ilvl="{i}"><w:start w:val="{max(0, start)}"/><w:numFmt w:val="{fmt}"/>'
                f'<w:lvlText w:val="{_attr(text)}"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{_twips(max(hanging, indent))}" '
                f'w:hanging="{_twips(hanging)}"/></w:pPr></w:lvl>')

        abstracts = "".join(
            f'<w:abstractNum w:abstractNumId="{n.id - 1}"><w:multiLevelType w:val="hybridMultilevel"/>'
            + "".join(level(i, n) for i in range(9)) + "</w:abstractNum>"
            for n in self.doc.lists)
        nums = "".join(f'<w:num w:numId="{n.id}"><w:abstractNumId w:val="{n.id - 1}"/></w:num>' for n in self.doc.lists)
        return f'{_HDR}<w:numbering xmlns:w="{_W}">{abstracts}{nums}</w:numbering>'

    def margin_part(self, tag: str, blocks: list, part: _Part) -> str:
        for b in blocks:
            if not isinstance(b, Image):
                b.space_before, b.space_after = 0, 0
        content = "".join(self.image_paragraph(b, part) if isinstance(b, Image) else self.paragraph(b) for b in blocks)
        return f'{_HDR}<w:{tag} {_NS}>{content or "<w:p/>"}</w:{tag}>'


def _relationships(items) -> str:
    body = "".join(f'<Relationship Id="{rid}" Type="{kind}" Target="{target}"/>' for rid, kind, target in items)
    return f'{_HDR}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{body}</Relationships>'


def write_docx(doc: Document, path) -> None:
    writer = _Writer(doc)
    files: dict[str, str] = {}
    overrides = {"/word/document.xml": _TYPE + "document.main+xml", "/word/styles.xml": _TYPE + "styles+xml",
                 "/word/settings.xml": _TYPE + "settings+xml"}
    rels = [("rId1", f"{_R}/styles", "styles.xml"), ("rId2", f"{_R}/settings", "settings.xml")]
    if doc.lists:
        rels.append(("rId3", f"{_R}/numbering", "numbering.xml"))
        overrides["/word/numbering.xml"] = _TYPE + "numbering+xml"
        files["word/numbering.xml"] = writer.numbering()

    refs = ""
    if doc.header or doc.footer:
        kinds = ("default", "first") if doc.title_page else ("default",)
        for tag, short, blocks in (("hdr", "header", doc.header), ("ftr", "footer", doc.footer)):
            for kind in kinds:
                name = f"{short}{1 if kind == 'default' else 2}.xml"
                part = _Part(writer)
                files[f"word/{name}"] = writer.margin_part(tag, blocks if kind == "default" else [], part)
                if part.rels:
                    files[f"word/_rels/{name}.rels"] = _relationships(
                        (rid, f"{_R}/image", f"media/{target}") for rid, target in part.rels)
                overrides[f"/word/{name}"] = f"{_TYPE}{short}+xml"
                rid = f"rId{short.title()}{kind.title()}"
                rels.append((rid, f"{_R}/{short}", name))
                refs += f'<w:{short}Reference w:type="{kind}" r:id="{rid}"/>'
        # The schema wants every header reference before the footer references.
        refs = "".join(sorted(re.findall(r"<[^>]+/>", refs), key=lambda r: not r.startswith("<w:header")))

    body = _Part(writer)
    files["word/document.xml"] = f"{_HDR}<w:document {_NS}><w:body>{writer.body(body, refs)}</w:body></w:document>"
    rels += [(rid, f"{_R}/image", f"media/{target}") for rid, target in body.rels]
    files["word/styles.xml"] = writer.styles()
    files["word/_rels/document.xml.rels"] = _relationships(rels)
    files["word/settings.xml"] = (
        f'{_HDR}<w:settings xmlns:w="{_W}"><w:defaultTabStop w:val="720"/><w:characterSpacingControl w:val="doNotCompress"/>'
        '<w:compat><w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" '
        'w:val="15"/></w:compat></w:settings>')

    package = "http://schemas.openxmlformats.org/package/2006"
    overrides["/docProps/core.xml"] = "application/vnd.openxmlformats-package.core-properties+xml"
    overrides["/docProps/app.xml"] = "application/vnd.openxmlformats-officedocument.extended-properties+xml"
    types = (
        f'{_HDR}<Types xmlns="{package}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
        '<Default Extension="jpeg" ContentType="image/jpeg"/>'
        + "".join(f'<Override PartName="{name}" ContentType="{kind}"/>' for name, kind in overrides.items())
        + "</Types>")
    root = _relationships([
        ("rId1", f"{_R}/officeDocument", "word/document.xml"),
        ("rId2", f"{package}/relationships/metadata/core-properties", "docProps/core.xml"),
        ("rId3", f"{_R}/extended-properties", "docProps/app.xml"),
    ])
    title = f"<dc:title>{_text(doc.title)}</dc:title>" if doc.title else ""
    core = (f'{_HDR}<cp:coreProperties xmlns:cp="{package}/metadata/core-properties" '
            f'xmlns:dc="http://purl.org/dc/elements/1.1/">{title}</cp:coreProperties>')
    app = f'{_HDR}<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"/>'

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        # The content types come first, which is what lets tools tell a .docx from any other zip.
        out.writestr("[Content_Types].xml", types)
        out.writestr("_rels/.rels", root)
        out.writestr("word/document.xml", files.pop("word/document.xml"))
        for name, content in files.items():
            out.writestr(name, content)
        out.writestr("docProps/core.xml", core)
        out.writestr("docProps/app.xml", app)
        for name, data in writer.pictures.values():
            out.writestr(f"word/media/{name}", data, compress_type=zipfile.ZIP_STORED)
