"""Plain text as HTML, so pandoc keeps it as written. Runs inside the sandbox.

pandoc has no plain text reader. Read as Markdown, lines run together, a line starting with # becomes
a heading, and asterisks and underscores disappear.
"""

import html
import re
import sys


def line_html(line):
    line = html.escape(line.expandtabs(4), quote=False)
    # HTML folds runs of spaces into one, so all but the last of each run has to be a fixed space.
    line = re.sub(r" {2,}", lambda m: "\xa0" * (len(m.group()) - 1) + " ", line)
    return "\xa0" + line[1:] if line.startswith(" ") else line


def main():
    source, output = sys.argv[1:3]
    with open(source, encoding="utf-8", errors="replace") as fh, open(output, "w", encoding="utf-8") as out:
        out.write('<!doctype html><html><head><meta charset="utf-8"></head><body>\n')
        paragraph = []
        found = False

        def flush():
            if paragraph:
                out.write("<p>" + "<br>\n".join(paragraph) + "</p>\n")
                paragraph.clear()

        for line in fh:
            line = line.rstrip("\r\n")
            if line.strip():
                found = True
                paragraph.append(line_html(line))
            else:
                flush()
        flush()
        out.write("</body></html>\n")
    if not found:
        # A scanned page's text is just a page break. The result would be an empty file.
        sys.exit(79)  # "No readable text was found in this file."


main()
