# Format coverage

Generated from real conversions on the running service by `scripts/coverage.py --all`, which runs every
conversion the catalog offers from every test file. Regenerate it after changing engines.

- **Run on:** x86_64, job isolation: landlock-7, one job at a time. Not run on a Raspberry Pi.
- **Formats in the catalog:** 915
- **Test files:** 165, each a real file of its format
- **Conversions offered from them, and all run:** 9,040
- **Passed:** 9,001. **Correctly reported no text to extract:** 39. **Failed:** 0
- **Target formats reached:** 415

Each file is only offered formats of its own kind (see the README). Formats with no test file here are
offered because the tool that handles them says it supports them, within that rule, and haven't been run
in this test. A rare format the tool lists can still fail on a real file.

The test files are small. Limits that only show on a full-size photo, a high-definition video or
48 kHz sound were looked for separately, on a smaller set of formats.

A conversion that passed produced a non-empty file that passed the type check. About 50 common targets
are checked for their exact type. For the rest, the check only catches output that's plainly some
other common format. Nobody looked at the content, so this says the conversion works, not that the
result looks perfect.

## By grade, of the conversions that passed

| Grade | Count |
|---|---|
| exact | 2,383 |
| lossy | 3,782 |
| extract | 800 |
| package | 2,036 |

## By engine

| Engine | Passed | Failed |
|---|---|---|
| Archive tools | 152 | 0 |
| Assimp | 71 | 0 |
| Calibre | 431 | 0 |
| DCMTK | 119 | 0 |
| DjVuLibre | 33 | 0 |
| Encode | 330 | 0 |
| ExifTool | 165 | 0 |
| FFmpeg | 1,360 | 0 |
| FluidSynth | 37 | 0 |
| FontForge | 16 | 0 |
| GDAL | 129 | 0 |
| Ghostscript | 23 | 0 |
| Graphviz | 94 | 0 |
| ImageMagick | 2,430 | 0 |
| Inkscape | 107 | 0 |
| LibreDWG | 2 | 0 |
| LibreOffice | 758 | 0 |
| Open Babel | 439 | 0 |
| OpenSCAD | 13 | 0 |
| PDF reflow | 16 | 0 |
| Package | 1,706 | 0 |
| Poppler | 114 | 0 |
| Potrace | 3 | 0 |
| Settings files | 238 | 0 |
| Strings | 143 | 0 |
| Tables | 437 | 0 |
| Tika | 2 | 0 |
| VTracer | 20 | 0 |
| WeasyPrint | 27 | 0 |
| XeLaTeX | 3 | 0 |
| chdman | 24 | 0 |
| dvisvgm | 1 | 0 |
| fontTools | 21 | 0 |
| libheif | 26 | 0 |
| libjxl | 151 | 0 |
| librsvg | 90 | 0 |
| libvips | 238 | 0 |
| ncdump | 1 | 0 |
| ncgen | 1 | 0 |
| pandoc | 843 | 0 |
| qemu-img | 42 | 0 |
| resvg | 74 | 0 |
| samtools | 2 | 0 |

## Blocked

These fail with the test file, are listed in `worker/known_bad_pairs.json`, and the catalog never offers
them, so they aren't counted above.

| From | To | Why |
|---|---|---|
| `dwg` | `step` | Assimp can't convert what LibreDWG reads from the drawing |
| `fits` | `emf`, `fodg`, `odg`, `wmf` | The file holds several pictures and these formats take one |
| `mol2` | `gro`, `mcif`, `mmcif` | Open Babel crashes on this molecule |
| `shp` | `gxt` | Geoconcept needs a coordinate system, which a lone `.shp` doesn't carry |
| `xyz` | `copy`, `fs` | Open Babel's copy and search-index outputs don't work from XYZ |
