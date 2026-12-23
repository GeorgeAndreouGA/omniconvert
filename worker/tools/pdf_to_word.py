"""PDF to a Word document with real paragraphs, headings, lists and tables. Runs inside the sandbox."""

import sys
from pathlib import Path

# Python is started isolated (-I), so the application folder has to be added by hand.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from worker.pdfword import NothingToConvert, convert  # noqa: E402
from worker.pdfword.extract import PasswordRequired  # noqa: E402


def main():
    source, output = sys.argv[1:3]
    try:
        convert(source, output)
    except PasswordRequired:
        # The supervisor turns this word into a plain explanation.
        print("password required", file=sys.stderr)
        sys.exit(1)
    except NothingToConvert:
        sys.exit(79)


main()
