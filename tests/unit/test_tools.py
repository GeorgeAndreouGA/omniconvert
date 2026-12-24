"""The helper tools that run inside the sandbox, run here the way the worker runs them: as programs.

The table and settings tests need the worker's Python libraries, and are skipped without them:
    pip install pandas pyarrow openpyxl python-calamine pyyaml tomli-w xmltodict defusedxml
"""

import codecs
import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "worker" / "tools"
GREEK = "Καλημέρα κόσμε. Αυτή είναι μια δοκιμή."


def tool(name, *args):
    return subprocess.run([sys.executable, "-I", str(TOOLS / name), *map(str, args)], capture_output=True, check=False, timeout=120)


def normalize(tmp_path, data, fmt):
    source, target = tmp_path / "source", tmp_path / f"target.{fmt}"
    source.write_bytes(data)
    done = tool("normalize_text.py", source, target, fmt)
    assert done.returncode == 0, done.stderr
    return target


# ---- text encodings and CSV separators ----
@pytest.mark.parametrize("encoding,text", [
    ("cp1253", f"1\r\n00:00:01,000 --> 00:00:02,000\r\n{GREEK}\r\n"),
    ("iso-8859-7", "Άλλη μια γραμμή με ελληνικά, Άννα."),
    ("cp1252", "Café crème à côté, señor. Déjà vu, naïve façade."),
    ("cp1251", "Привет, мир. Это обычная русская строка с большим количеством слов."),
    ("utf-16", GREEK),
    ("utf-16-le", GREEK),
    ("utf-8-sig", GREEK),
])
def test_text_becomes_utf8(tmp_path, encoding, text):
    result = normalize(tmp_path, text.encode(encoding), "srt")
    assert result.read_bytes() == text.encode("utf-8")


def test_utf8_text_is_linked_not_copied(tmp_path):
    result = normalize(tmp_path, GREEK.encode(), "txt")
    assert result.is_symlink() and result.read_bytes() == GREEK.encode()


def test_binary_is_left_alone(tmp_path):
    data = bytes(range(256)) * 4
    assert normalize(tmp_path, data, "txt").read_bytes() == data


def test_greek_excel_csv_gets_commas_and_keeps_its_values(tmp_path):
    data = "Όνομα;Ποσό\r\nΓιώργος;12,50\r\nΜαρία;7,00\r\n".encode("cp1253")
    result = normalize(tmp_path, data, "csv").read_text(encoding="utf-8")
    assert result == 'Όνομα,Ποσό\nΓιώργος,"12,50"\nΜαρία,"7,00"\n'


@pytest.mark.parametrize("data", [b"a;x,b\n1,2\n3,4\n", b'name,note\nx,"a;b;c"\n', b"one column\nonly; here\n"])
def test_a_comma_csv_is_not_resplit(tmp_path, data):
    assert normalize(tmp_path, data, "csv").read_bytes() == data


def test_excel_separator_hint(tmp_path):
    assert normalize(tmp_path, b"sep=;\r\na;b\r\n1;2\r\n", "csv").read_bytes() == b"a,b\n1,2\n"


def test_html_is_converted_from_the_charset_it_declares(tmp_path):
    page = f"<html><head><meta charset='windows-1253'></head><body>{GREEK}</body></html>"
    result = normalize(tmp_path, page.encode("cp1253"), "html").read_text(encoding="utf-8")
    assert GREEK in result and "charset='utf-8'" in result


def test_plain_text_keeps_its_lines_and_symbols(tmp_path):
    source, output = tmp_path / "in.txt", tmp_path / "out.html"
    source.write_text("# not a heading\nfirst_name *x* <b>\n    indented\n\nnext\n", encoding="utf-8")
    assert tool("text_to_html.py", source, output).returncode == 0
    html = output.read_text(encoding="utf-8")
    assert "<p># not a heading<br>\nfirst_name *x* &lt;b&gt;<br>\n\xa0\xa0\xa0 indented</p>" in html
    assert "<p>next</p>" in html


def test_a_page_with_no_words_says_so(tmp_path):
    # pandoc made an empty file from a scanned page's text, which was then reported as a failed conversion.
    source, output = tmp_path / "in.txt", tmp_path / "out.html"
    source.write_bytes(b"\x0c\n \n")
    assert tool("text_to_html.py", source, output).returncode == 79


# ---- readable strings ----
@pytest.mark.parametrize("size", [5000, 1024 * 1024, 3 * 1024 * 1024 + 17])
@pytest.mark.parametrize("ending", [b"", b"\n\x00"])
def test_a_long_line_is_not_cut_short(tmp_path, size, ending):
    source, output = tmp_path / "in", tmp_path / "out"
    line = (b"0123456789abcdef" * (size // 16 + 1))[:size]
    source.write_bytes(b"\x00first string\x00" + line + ending)
    assert tool("encode.py", source, output, "strings").returncode == 0
    assert output.read_bytes() == b"first string\n" + line + b"\n"


# ---- settings files ----
def config(tmp_path, data, src, dst):
    source, output = tmp_path / "in", tmp_path / "out"
    source.write_bytes(data)
    done = tool("config_convert.py", source, output, src, dst)
    assert done.returncode == 0, done.stderr.decode()
    return output.read_text(encoding="utf-8")


def test_ini_without_sections_keeps_its_names(tmp_path):
    assert json.loads(config(tmp_path, b"UserName = George\nPort=8080\n", "ini", "json")) == {"UserName": "George", "Port": "8080"}


def test_ini_with_a_byte_order_mark_and_a_default_section(tmp_path):
    data = codecs.BOM_UTF8 + b"Top=1\n[DEFAULT]\nShared=1\n[Server]\nHostName = 100%x\n"
    assert json.loads(config(tmp_path, data, "ini", "json")) == {"Top": "1", "DEFAULT": {"Shared": "1"}, "Server": {"HostName": "100%x"}}


def test_json_to_ini_and_back(tmp_path):
    written = config(tmp_path, json.dumps({"Name": "x", "Main": {"Key": "v"}}).encode(), "json", "ini")
    assert written.startswith("Name = x\n") and "[Main]\nKey = v" in written


def test_json_with_a_byte_order_mark(tmp_path):
    assert json.loads(config(tmp_path, codecs.BOM_UTF8 + b'{"a": 1}', "json", "json")) == {"a": 1}


def test_yaml_with_several_documents(tmp_path):
    pytest.importorskip("yaml")
    assert json.loads(config(tmp_path, b"a: 1\n---\nb: 2\n", "yaml", "json")) == [{"a": 1}, {"b": 2}]


def test_xml_keeps_its_namespace_prefixes(tmp_path):
    pytest.importorskip("xmltodict")
    pytest.importorskip("defusedxml")
    data = b'<cfg xmlns="urn:a" xmlns:x="urn:x"><x:Name>n</x:Name></cfg>'
    assert json.loads(config(tmp_path, data, "xml", "json")) == {"cfg": {"@xmlns": "urn:a", "@xmlns:x": "urn:x", "x:Name": "n"}}


# ---- tables ----
def table(tmp_path, data, src, dst, name="out"):
    pytest.importorskip("pandas")
    pytest.importorskip("openpyxl")
    pytest.importorskip("python_calamine")
    source, output, folder = tmp_path / f"in.{src}", tmp_path / f"{name}.{dst}", tmp_path / f"{name}-many"
    folder.mkdir()
    if data is not None:
        source.write_bytes(data)
    done = tool("data_convert.py", source, output, src, dst, folder)
    assert done.returncode == 0, done.stderr.decode()
    return output if output.exists() else folder


ROWS = ("code,name,price,big,formula\n00123,NA,3.14159265358979,12345678901234567890,=1+1\n"
        "00007,,1e-12,1,N/A\n").encode()


def test_csv_to_json_changes_no_value(tmp_path):
    found = json.loads(table(tmp_path, ROWS, "csv", "json").read_text(encoding="utf-8"))
    assert found == [
        {"code": "00123", "name": "NA", "price": 3.14159265358979, "big": "12345678901234567890", "formula": "=1+1"},
        {"code": "00007", "name": None, "price": 1e-12, "big": "1", "formula": "N/A"},
    ]


def test_csv_to_workbook_keeps_text_as_text(tmp_path):
    path = table(tmp_path, ROWS, "csv", "xlsx")
    import openpyxl
    rows = [[(c.value, c.data_type) for c in row] for row in openpyxl.load_workbook(path).active.iter_rows(min_row=2)]
    assert rows[0] == [("00123", "s"), ("NA", "s"), (3.14159265358979, "n"), ("12345678901234567890", "s"), ("=1+1", "s")]


def test_csv_to_tsv_is_exact(tmp_path):
    assert table(tmp_path, b"a,b\n1.50,007\n", "csv", "tsv").read_bytes() == b"a\tb\n1.50\t007\n"


def test_rows_longer_than_the_header_are_kept(tmp_path):
    assert table(tmp_path, b"a,b\n1,2,3\n4\n", "csv", "tsv").read_bytes() == b"a\tb\t\n1\t2\t3\n4\t\t\n"


def test_nested_values_are_written_as_json(tmp_path):
    data = b'[{"id": 1, "tags": ["x", "y"], "meta": {"k": "v"}}, {"id": 2}]'
    assert table(tmp_path, data, "json", "csv").read_text() == 'id,tags,meta.k\n1,"[""x"", ""y""]",v\n2,,\n'
    import sqlite3
    conn = sqlite3.connect(table(tmp_path, data, "json", "sqlite", name="db"))
    assert conn.execute('SELECT id, tags, "meta.k" FROM data').fetchall() == [(1, '["x", "y"]', "v"), (2, None, None)]


def test_json_lines_keep_the_shape(tmp_path):
    data = b'[{"a": {"b": 1}}, {"c": [1.5]}]'
    assert table(tmp_path, data, "json", "jsonl").read_text() == '{"a":{"b":1}}\n{"c":[1.5]}\n'


def test_a_sheet_to_csv_has_no_invented_headers_or_empty_files(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    import datetime
    book = openpyxl.Workbook()
    sheet = book.active
    for row in (["name", None, "qty", "when"], ["a", "x", 1, datetime.datetime(2026, 1, 5)], ["b", None, None, None]):
        sheet.append(row)
    book.create_sheet("Sheet2")
    book.save(tmp_path / "in.xlsx")
    assert table(tmp_path, None, "xlsx", "csv").read_text() == "name,,qty,when\na,x,1,2026-01-05\nb,,,\n"


def test_tables_with_alike_names_are_all_kept(tmp_path):
    import sqlite3
    conn = sqlite3.connect(tmp_path / "in.sqlite")
    conn.execute('CREATE TABLE "a b" (big INT)')
    conn.execute("CREATE TABLE a_b (y TEXT)")
    conn.execute('INSERT INTO "a b" VALUES (9007199254740993), (NULL)')
    conn.commit()
    conn.close()
    folder = table(tmp_path, None, "sqlite", "csv")
    assert sorted(p.name for p in folder.iterdir()) == ["a_b.csv", "a_b_2.csv"]
    assert "9007199254740993" in (folder / "a_b.csv").read_text()


def test_times_with_a_zone_can_go_in_a_workbook(tmp_path):
    pd = pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    frame = pd.DataFrame({"when": pd.to_datetime(["2026-01-05T10:00:00Z"]), "tags": [["a"]]})
    frame.to_parquet(tmp_path / "in.parquet")
    import openpyxl
    sheet = openpyxl.load_workbook(table(tmp_path, None, "parquet", "xlsx")).active
    assert [c.value.isoformat() if hasattr(c.value, "isoformat") else c.value for c in sheet[2]] == ["2026-01-05T10:00:00", '["a"]']
    assert pd.read_stata(table(tmp_path, None, "parquet", "dta", name="stata")).values.tolist() == [
        [pd.Timestamp("2026-01-05T10:00:00"), '["a"]']]


# ---- maps ----
def test_a_geopackage_is_asked_about_geometry_in_ogr_sql(tmp_path):
    # -where on a GeoPackage goes to SQLite, which has no OGR_GEOMETRY, so a File Geodatabase couldn't
    # be made from one. GDAL isn't installed here, so stand-ins record what it would have been asked.
    calls = tmp_path / "calls"
    layers = {"layers": [{"name": "sample", "featureCount": 1, "geometryFields": [{"type": "Point"}]}]}
    for name in ("ogr2ogr", "ogrinfo"):
        stand_in = tmp_path / name
        stand_in.write_text(
            f"#!{sys.executable}\nimport json, sys\n"
            f"open({str(calls)!r}, 'a').write(json.dumps(sys.argv) + '\\n')\n"
            f"if sys.argv[0].endswith('ogrinfo'):\n    print(json.dumps({layers!r}))\n")
        stand_in.chmod(0o755)
    done = subprocess.run([sys.executable, "-I", str(TOOLS / "vector_convert.py"), "in.gpkg", str(tmp_path / "out.gdb"),
                           "GPKG", "OpenFileGDB", str(tmp_path)], capture_output=True, check=False, timeout=60,
                          env={"PATH": str(tmp_path)})
    assert done.returncode == 0, done.stderr
    asked = [json.loads(line) for line in calls.read_text().splitlines()]
    made = [call for call in asked if call[0].endswith("ogr2ogr")]
    assert made and all("OGRSQL" in call and "-where" not in call for call in made)


# ---- video, sound, drawings and molecules ----
def commands(engine, tmp_path, source, target, final=""):
    from worker.engines.base import Step

    step = Step(src=tmp_path / f"input.{source}", src_fmt=source, dst_fmt=target, src_ext=source, out_ext=target,
                out=tmp_path, work=tmp_path, home=tmp_path, tmp=tmp_path, threads=1, max_bytes=1, final_fmt=final)
    return engine.commands(step)


@pytest.mark.parametrize("target,options", [
    ("mmf", ["-ar", "44100", "-ac", "1"]),
    ("rso", ["-ar", "8000", "-ac", "1"]),
])
def test_one_channel_sound_formats(tmp_path, target, options):
    from worker.engines.media import FFmpeg

    engine = FFmpeg()
    engine.audio_targets = {target}
    argv = " ".join(map(str, commands(engine, tmp_path, "wav", target)[0]))
    assert " ".join(options) in argv


def test_video_options_that_bring_their_own_filter_are_not_overridden(tmp_path):
    from worker.engines.media import FFmpeg

    cpk = commands(FFmpeg(), tmp_path, "mp4", "cpk")[0]
    assert cpk.count("-vf") == 1 and "/4" in cpk[cpk.index("-vf") + 1]
    dv = commands(FFmpeg(), tmp_path, "mp4", "dv")[0]
    assert "apad" in dv[dv.index("-af") + 1] and "-shortest" in dv


def test_a_silent_video_is_said_to_have_no_sound():
    from worker.main import explain_failure

    silent = b"[out#0/wav @ 0x1] Output file does not contain any stream"
    assert explain_failure("FFmpeg", 234, silent) == "This file has no sound to convert."
    assert "sound" not in explain_failure("FFmpeg", 234, silent.replace(b"wav", b"gif"))


@pytest.mark.parametrize("source,target,flag", [
    ("smi", "sdf", "--gen2D"),
    ("inchi", "xyz", "--gen3D"),
    ("smi", "inchi", None),
    ("mol", "xyz", None),  # already has positions, which mustn't be made up again
])
def test_molecules_without_positions_are_given_them(tmp_path, source, target, flag):
    from worker.engines.technical import OpenBabel

    engine = OpenBabel()
    engine.tokens = {source: source, target: target}
    argv = commands(engine, tmp_path, source, target)[0]
    assert [a for a in argv if str(a).startswith("--gen")] == ([flag] if flag else [])


def test_a_picture_for_a_metafile_gets_a_page_it_can_hold(tmp_path):
    from worker.engines.images import ImageMagick

    engine = ImageMagick()
    engine.tokens = {"png": "PNG", "eps": "EPS", "rgf": "RGF"}
    assert "density" in commands(engine, tmp_path, "png", "eps", final="wmf")[0]
    assert "density" not in commands(engine, tmp_path, "png", "eps", final="emf")[0]
    assert "254x254>" in commands(engine, tmp_path, "png", "rgf")[0]


def test_calibre_failing_on_blank_pages_says_there_is_no_text():
    from worker.main import explain_failure

    stderr = b"ValueError: Could not find chunk for aid: b'0'"
    assert explain_failure("Calibre", 1, stderr) == "No readable text was found in this file."
