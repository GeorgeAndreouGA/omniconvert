"""Tables between formats. Runs inside the sandbox.

Pickle is never read: pandas and NumPy both support it, and loading one runs arbitrary code. So there
is no read_pickle here, read_hdf is avoided for the same reason, and np.load has allow_pickle=False.

Values come across as they are. A CSV is read as text, and a column only becomes numbers in a typed
format when that changes nothing: "00123" keeps its zeros, "NA" stays "NA", and "=1+1" is text in a
workbook, never a formula.
"""

import csv
import datetime as dt
import decimal
import html
import json
import math
import re
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

GRIDS = ("xlsx", "xlsm", "xltx", "xls", "xlsb", "ods")
TEXT_OUT = ("csv", "tsv")
# A plain number: no leading zeros, plus signs, spaces or thousands separators.
INTEGER = re.compile(r"-?(0|[1-9][0-9]*)\Z")
NUMBER = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?\Z")


class Table:
    """columns: the header as written. frame: the rows under it, with columns numbered from 0."""

    def __init__(self, name, columns, frame):
        self.name = name
        self.columns = columns
        self.frame = frame
        frame.columns = range(frame.shape[1])

    @classmethod
    def from_frame(cls, name, frame):
        return cls(name, [str(c) for c in frame.columns], frame.copy())


def unique(names, fill="column"):
    """Every name filled in and different, ignoring case, as SQLite and Windows file names require."""
    seen, result = set(), []
    for index, name in enumerate(names):
        base = str(name) if str(name).strip() else f"{fill}_{index + 1}"
        candidate, number = base, 1
        while candidate.lower() in seen:
            number += 1
            candidate = f"{base}_{number}"
        seen.add(candidate.lower())
        result.append(candidate)
    return result


def grid_table(name, rows):
    """The first row is the header."""
    if not len(rows):
        return Table(name, [], pd.DataFrame())
    frame = pd.DataFrame(rows[1:], columns=range(len(rows[0])), dtype=object)
    return Table(name, list(rows[0]), frame)


def read_delimited(path, sep):
    try:
        cells = pd.read_csv(path, sep=sep, header=None, dtype=object, keep_default_na=False, na_filter=False,
                            encoding="utf-8-sig").fillna("").values.tolist()
    except pd.errors.EmptyDataError:
        cells = []
    except pd.errors.ParserError:
        # Rows longer than the header. Widen the table; dropping or shifting cells would be worse.
        csv.field_size_limit(1 << 30)
        with open(path, encoding="utf-8-sig", newline="") as fh:
            cells = [row for row in csv.reader(fh, delimiter=sep) if row]
        width = max((len(row) for row in cells), default=0)
        cells = [row + [""] * (width - len(row)) for row in cells]
    return grid_table("data", cells)


def flatten(record, prefix=""):
    """Nested objects become dotted columns. Lists stay as they are."""
    if not isinstance(record, dict):
        return {prefix.rstrip(".") or "value": record}
    flat = {}
    for key, value in record.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            flat.update(flatten(value, f"{name}."))
        else:
            flat[name] = value
    return flat


def records_table(records):
    rows = [flatten(record) for record in records]
    columns = list(dict.fromkeys(key for row in rows for key in row))
    frame = pd.DataFrame([[row.get(c) for c in columns] for row in rows], columns=range(len(columns)), dtype=object)
    return Table("data", columns, frame)


def read_json_records(path, fmt):
    with open(path, encoding="utf-8-sig") as fh:
        if fmt == "jsonl":
            return [json.loads(line) for line in fh if line.strip()]
        loaded = json.load(fh)
    return loaded if isinstance(loaded, list) else [loaded]


def read_tables(path, fmt):
    if fmt == "csv":
        return [read_delimited(path, ",")]
    if fmt == "tsv":
        return [read_delimited(path, "\t")]
    if fmt in GRIDS:
        # Calamine is one memory-safe reader for all four, and it never evaluates anything.
        sheets = pd.read_excel(path, sheet_name=None, header=None, engine="calamine", dtype=object,
                               keep_default_na=False, na_filter=False)
        return [grid_table(name, frame.values.tolist()) for name, frame in sheets.items()]
    if fmt in ("json", "jsonl"):
        return [records_table(read_json_records(path, fmt))]
    if fmt == "parquet":
        return [Table.from_frame("data", pd.read_parquet(path, dtype_backend="numpy_nullable"))]
    if fmt == "feather":
        return [Table.from_frame("data", pd.read_feather(path, dtype_backend="numpy_nullable"))]
    if fmt == "orc":
        return [Table.from_frame("data", pd.read_orc(path, dtype_backend="numpy_nullable"))]
    if fmt == "dta":
        return [Table.from_frame("data", pd.read_stata(path))]
    if fmt == "sas7bdat":
        # One format id covers both kinds of SAS file, so the name can't say which this is.
        try:
            frame = pd.read_sas(path, format="sas7bdat", encoding="infer")
        except ValueError:
            frame = pd.read_sas(path, format="xport", encoding="utf-8")
        return [Table.from_frame("data", frame)]
    if fmt == "sav":
        import pyreadstat
        return [Table.from_frame("data", pyreadstat.read_sav(path)[0])]
    if fmt == "sqlite":
        # Read-only and immutable: nothing in the file can write anything or load an extension.
        conn = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
        conn.execute("PRAGMA trusted_schema=OFF")
        names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        tables = []
        for name in names:
            quoted = '"' + name.replace('"', '""') + '"'
            cursor = conn.execute(f"SELECT * FROM {quoted}")
            # Not through pandas, which turns a column of large ids with a gap in it into rounded floats.
            frame = pd.DataFrame(cursor.fetchall(), columns=range(len(cursor.description)), dtype=object)
            tables.append(Table(name, [d[0] for d in cursor.description], frame))
        conn.close()
        return tables
    if fmt == "mat":
        from scipy.io import loadmat
        return [Table.from_frame(name, _array_frame(value)) for name, value in loadmat(path).items() if not name.startswith("__")]
    if fmt == "npy":
        return [Table.from_frame("data", _array_frame(np.load(path, allow_pickle=False)))]
    if fmt == "hdf5":
        import h5py
        tables = []
        with h5py.File(path, "r") as store:
            def visit(name, node):
                if isinstance(node, h5py.Dataset) and node.ndim <= 2:
                    tables.append(Table.from_frame(name.replace("/", "_"), _array_frame(node[()])))
            store.visititems(visit)
        return tables
    raise ValueError(fmt)


def _array_frame(value):
    array = np.squeeze(np.asarray(value))
    if array.ndim == 0:
        array = array.reshape(1)
    if array.ndim > 2:
        array = array.reshape(array.shape[0], -1)
    return pd.DataFrame(array)


def plain(value):
    """One value as something JSON can hold, with nothing rounded."""
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, np.ndarray)):
        return [plain(v) for v in value]
    if isinstance(value, np.generic) and not isinstance(value, (np.datetime64, np.timedelta64)):
        value = value.item()
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, np.datetime64):
        value = pd.Timestamp(value)
        if value is pd.NaT:
            return None
    if isinstance(value, dt.datetime):
        timespec = "milliseconds" if value.microsecond % 1000 == 0 else "microseconds"
        return value.isoformat(timespec=timespec).replace("+00:00", "Z")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, decimal.Decimal):
        number = float(value)
        return number if decimal.Decimal(repr(number)) == value else str(value)
    return str(value)


def cell_text(value):
    """One value as it should read in a CSV."""
    if isinstance(value, str):
        return value
    if isinstance(value, np.generic) and not isinstance(value, (np.datetime64, np.timedelta64)):
        return "" if isinstance(value, np.floating) and np.isnan(value) else str(value)
    if isinstance(value, (dict, list, tuple, set, np.ndarray)):
        return json.dumps(plain(value), ensure_ascii=False)
    if value is None or value is pd.NA or value is pd.NaT:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    if isinstance(value, dt.datetime):
        if value.tzinfo is None and value.time() == dt.time():
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def missing(value):
    if value is None or value is pd.NA or value is pd.NaT or (isinstance(value, str) and value == ""):
        return True
    return isinstance(value, (float, np.floating)) and math.isnan(value)


def typed_text(values, limit):
    """A column of CSV text as numbers or true/false, but only if every value survives the change."""
    present = [v for v in values if v != ""]
    if present:
        if all(INTEGER.match(v) and len(v) < 21 and -limit <= int(v) <= limit for v in present):
            return pd.array([int(v) if v else None for v in values], dtype="Int64")
        # More than 15 digits can't be held exactly in a float.
        if all(NUMBER.match(v) and len(v.split("e")[0].split("E")[0].replace("-", "").replace(".", "").lstrip("0")) <= 15
               and math.isfinite(float(v)) for v in present):
            return pd.array([float(v) if v else None for v in values], dtype="Float64")
        if all(v.lower() in ("true", "false") for v in present):
            return pd.array([v.lower() == "true" if v else None for v in values], dtype="boolean")
    return pd.array([v if v != "" else None for v in values], dtype=object)


def typed_objects(values, limit):
    """A column of mixed Python values (a sheet, JSON, a database) as one type a typed format can hold."""
    values = [None if missing(v) else v for v in values]
    present = [v for v in values if v is not None]
    kinds = {bool if isinstance(v, (bool, np.bool_)) else int if isinstance(v, (int, np.integer))
             else float if isinstance(v, (float, np.floating)) else dt.datetime if isinstance(v, dt.datetime)
             else type(v) for v in present}
    if not kinds:
        return pd.array(values, dtype=object)
    if kinds == {int} and all(-limit <= v <= limit for v in present):
        return pd.array(values, dtype="Int64")
    if kinds <= {int, float} and float in kinds and all(-limit <= v <= limit for v in present if isinstance(v, (int, np.integer))):
        return pd.array(values, dtype="Float64")
    if kinds == {bool}:
        return pd.array(values, dtype="boolean")
    if kinds == {dt.datetime}:
        try:
            return pd.to_datetime(pd.Series(values, dtype=object)).array
        except (ValueError, TypeError, OverflowError):
            pass
    if kinds <= {str, dict, list, tuple, dt.date, dt.time, bytes, np.ndarray} and len(kinds) == 1:
        return pd.array(values, dtype=object)
    return pd.array([None if v is None else cell_text(v) for v in values], dtype=object)


def typed_frame(table, source_fmt, limit):
    """The table with real column names and one type per column."""
    columns = {}
    for name, position in zip(unique(table.columns), range(table.frame.shape[1])):
        series = table.frame.iloc[:, position]
        if series.dtype == object:
            values = series.tolist()
            if source_fmt in TEXT_OUT:
                columns[name] = typed_text(values, limit)
            else:
                columns[name] = typed_objects(values, limit)
        else:
            columns[name] = series.array
    return pd.DataFrame(columns, index=range(len(table.frame)))


def safe_name(name):
    cleaned = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(name))[:60]
    return cleaned or "table"


def write_sheets_html(tables, path):
    """One page with a table for each sheet, for when several sheets have to stay one file on the way to
    a document. It takes the place of the CSV file, and pandoc knows it by its first line."""
    def row(values, tag):
        return "<tr>" + "".join(f"<{tag}>{html.escape(cell_text(v)).replace(chr(10), '<br>')}</{tag}>" for v in values) + "</tr>\n"

    with open(path, "w", encoding="utf-8") as fh:
        fh.write('<!DOCTYPE html>\n<meta charset="utf-8">\n')
        for table in tables:
            fh.write(f"<h1>{html.escape(table.name)}</h1>\n")
            if not table.columns:
                continue
            fh.write("<table>\n<thead>" + row(table.columns, "th") + "</thead>\n<tbody>\n")
            for values in table.frame.itertuples(index=False, name=None):
                fh.write(row(values, "td"))
            fh.write("</tbody>\n</table>\n")


def write_delimited(table, path, sep):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, delimiter=sep, lineterminator="\n")
        if table.columns:
            writer.writerow([cell_text(c) for c in table.columns])
        for row in table.frame.itertuples(index=False, name=None):
            writer.writerow([cell_text(v) for v in row])


def json_records(table, source_fmt):
    if source_fmt in ("json", "jsonl"):
        # JSON to JSON Lines and back keeps its own shape: nothing flattened, no keys added.
        records = (plain(record) for record in table.records)
    else:
        if source_fmt in TEXT_OUT:
            frame = typed_frame(table, source_fmt, 2**63 - 1)
        else:
            frame = table.frame.copy()
            frame.columns = unique(table.columns)
        names = list(frame.columns)
        # A sheet's empty cell is "no value". In a CSV it's an empty string, which typing has dealt with.
        blank = "" if source_fmt in GRIDS else None
        records = ({n: None if isinstance(v, str) and v == blank else plain(v) for n, v in zip(names, row)}
                   for row in frame.itertuples(index=False, name=None))
    return records


def write_sheets_json(tables, source_fmt, path):
    """{sheet name: rows}, for when several sheets have to stay one file on the way to another format."""
    names = unique([t.name for t in tables], "table")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({n: list(json_records(t, source_fmt)) for n, t in zip(names, tables)}, fh, ensure_ascii=False)


def write_json(table, source_fmt, path, lines):
    records = json_records(table, source_fmt)
    with open(path, "w", encoding="utf-8") as fh:
        if lines:
            for record in records:
                fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
            return
        fh.write("[")
        for index, record in enumerate(records):
            body = json.dumps(record, ensure_ascii=False, indent=2).replace("\n", "\n  ")
            fh.write(("," if index else "") + "\n  " + body)
        fh.write("\n]\n")


def flat_frame(frame):
    """Lists and objects as JSON text, for formats whose cells hold a single value."""
    for name in frame.columns:
        if frame[name].dtype == object:
            frame[name] = pd.array(
                [cell_text(v) if isinstance(v, (dict, list, tuple, set, np.ndarray)) else v for v in frame[name]], dtype=object)
    return frame


def excel_value(value, illegal):
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, np.generic) and not isinstance(value, (np.datetime64, np.timedelta64)):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if isinstance(value, dt.datetime) and value.tzinfo is not None:
        value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)  # Excel has no time zones
    if isinstance(value, (dt.date, dt.datetime)) and value.year < 1900:
        return value.isoformat()  # before Excel's first date
    if isinstance(value, (bool, int, float, dt.date, dt.time, dt.timedelta, decimal.Decimal)):
        return value
    return illegal.sub("", cell_text(value))


def write_xlsx(tables, source_fmt, output):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    book = Workbook(write_only=True)
    titles = unique([safe_name(t.name)[:28] for t in tables])
    for title, table in zip(titles, tables):
        frame = flat_frame(typed_frame(table, source_fmt, 2**53))
        sheet = book.create_sheet(title[:31])

        def cell(value, bold=False):
            found = WriteOnlyCell(sheet, value=excel_value(value, ILLEGAL_CHARACTERS_RE))
            if found.data_type == "f":
                found.data_type = "s"  # text that starts with "=" is still text
            if bold:
                found.font = Font(bold=True)
            return found

        header = [cell_text(c) for c in table.columns]
        # Wide enough to read, from the header and the first rows.
        for position, name in enumerate(header, 1):
            longest = max([len(name), *(len(cell_text(v)) for v in frame.iloc[:200, position - 1])])
            sheet.column_dimensions[get_column_letter(position)].width = min(max(longest + 2, 9), 60)
        if header:
            sheet.append([cell(name, bold=True) for name in header])
        for row in frame.itertuples(index=False, name=None):
            sheet.append([cell(v) for v in row])
    book.save(output)


def write_one(table, source_fmt, path, fmt):
    if fmt in TEXT_OUT:
        write_delimited(table, path, "\t" if fmt == "tsv" else ",")
    elif fmt in ("json", "jsonl"):
        write_json(table, source_fmt, path, fmt == "jsonl")
    elif fmt in ("parquet", "feather", "orc"):
        frame = typed_frame(table, source_fmt, 2**63 - 1)
        {"parquet": frame.to_parquet, "feather": frame.to_feather, "orc": frame.to_orc}[fmt](path)
    elif fmt == "dta":
        frame = flat_frame(typed_frame(table, source_fmt, 2**53))
        frame.columns = unique([c if c[:1].isalpha() else f"v{c}" for c in frame.columns])
        for name in frame.columns:
            kind = str(frame[name].dtype)
            if kind in ("Int64", "Float64", "boolean"):
                if frame[name].isna().any() or kind == "Float64":
                    frame[name] = frame[name].astype("float64")
                else:
                    frame[name] = frame[name].astype("bool" if kind == "boolean" else "int64")
            elif isinstance(frame[name].dtype, pd.DatetimeTZDtype):
                frame[name] = frame[name].dt.tz_convert("UTC").dt.tz_localize(None)  # Stata has no time zones
            elif kind.startswith(("object", "string", "str", "timedelta", "category")):
                frame[name] = pd.array([cell_text(v) for v in frame[name]], dtype=object)
        frame.to_stata(path, write_index=False, version=118)
    else:
        raise ValueError(fmt)


def write_sqlite(tables, source_fmt, output):
    conn = sqlite3.connect(output)
    for name, table in zip(unique([safe_name(t.name) for t in tables], "table"), tables):
        frame = flat_frame(typed_frame(table, source_fmt, 2**63 - 1))
        for column in frame.columns:
            if frame[column].dtype == object:
                # Anything SQLite has no type for goes in as text.
                frame[column] = pd.array(
                    [v if v is None or isinstance(v, (str, bytes, float)) or (isinstance(v, int) and -2**63 <= v < 2**63)
                     else None if missing(v) else cell_text(v) for v in frame[column]], dtype=object)
        if len(frame.columns):
            frame.to_sql(name, conn, index=False)
    conn.close()


def main():
    source, output, src_fmt, dst_fmt, out_dir = sys.argv[1:6]
    final_fmt = sys.argv[6] if len(sys.argv) > 6 else ""
    if src_fmt in ("json", "jsonl") and dst_fmt in ("json", "jsonl"):
        table = Table("data", [], pd.DataFrame())
        table.records = read_json_records(source, src_fmt)
        tables = [table]
    else:
        tables = read_tables(source, src_fmt)
    if not tables:
        print("no tables found", file=sys.stderr)
        sys.exit(1)
    # Empty sheets would only add empty files to the download.
    if src_fmt in GRIDS:
        tables = [t for t in tables if t.columns] or tables[:1]

    if dst_fmt == "xlsx":
        write_xlsx(tables, src_fmt, output)
    elif dst_fmt == "sqlite":
        write_sqlite(tables, src_fmt, output)
    elif len(tables) == 1:
        write_one(tables[0], src_fmt, output, dst_fmt)
    elif dst_fmt == "json" and final_fmt not in ("", dst_fmt):
        write_sheets_json(tables, src_fmt, output)
    elif dst_fmt == "csv" and final_fmt not in ("", dst_fmt):
        write_sheets_html(tables, output)
    else:
        # Several sheets or tables and a one-table format: one file each, returned as a zip.
        suffix = Path(output).suffix.lstrip(".")
        for name, table in zip(unique([safe_name(t.name) for t in tables], "table"), tables):
            write_one(table, src_fmt, Path(out_dir) / f"{name}.{suffix}", dst_fmt)


if __name__ == "__main__":
    main()
