"""Vector maps between formats, with ogr2ogr. Runs inside the sandbox.

Run as:  vector_convert.py <source> <target> <source driver> <target driver> <temporary folder>

ogr2ogr on its own stops when a map doesn't fit the target's shape: a GPX file has waypoints and
tracks in separate layers but GeoJSON has no layers, shapefiles and File Geodatabases hold one kind of
geometry per layer, GPX won't take points and lines from one layer, and MapInfo wants at least one
attribute.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

# Formats that keep every layer. The rest hold one.
MANY_LAYERS = {"KML", "LIBKML", "GPKG", "ESRI Shapefile", "GML", "OpenFileGDB", "DXF", "SQLite", "PDS4", "XLSX", "ODS"}
FAMILIES = (
    ("points", ("POINT",)),
    ("multipoints", ("MULTIPOINT",)),
    ("lines", ("LINESTRING", "MULTILINESTRING")),
    ("polygons", ("POLYGON", "MULTIPOLYGON")),
)
# These hand -where to SQLite, which knows nothing of OGR_GEOMETRY, so they're asked in OGR's own SQL.
SQL_BACKED = {"GPKG", "SQLite", "MBTiles"}
GDB_TYPES = {"points": "POINT", "multipoints": "MULTIPOINT", "lines": "MULTILINESTRING", "polygons": "MULTIPOLYGON"}


def ogr2ogr(*args):
    subprocess.run(["ogr2ogr", *args], check=True, stdin=subprocess.DEVNULL)


def describe(path, driver, *options):
    """What ogrinfo says about each layer, or [] if it can't say."""
    argv = ["ogrinfo", "-json", "-so", "-if", driver, *(options or ["-al"])]
    done = subprocess.run([*argv, str(path)], capture_output=True, check=False, stdin=subprocess.DEVNULL, timeout=600)
    try:
        return list(json.loads(done.stdout)["layers"])
    except (ValueError, KeyError, TypeError):
        return []


def layers_of(path, driver, *options):
    """[(name, feature count, geometry type)], or [] if ogrinfo can't say."""
    return [(layer["name"], layer.get("featureCount", 0), (layer.get("geometryFields") or [{}])[0].get("type", "None"))
            for layer in describe(path, driver, *options)]


def is_mixed(kind):
    return kind.startswith(("Geometry", "Unknown"))


def where_kind(kinds):
    return "OGR_GEOMETRY IN (" + ", ".join(f"'{k}'" for k in kinds) + ")"


def pick(driver, layer, kinds):
    """The arguments that take one kind of geometry out of one layer. They go after the source."""
    if driver in SQL_BACKED:
        quoted = layer.replace("\\", "\\\\").replace('"', '\\"')
        return ["-dialect", "OGRSQL", "-sql", f'SELECT * FROM "{quoted}" WHERE {where_kind(kinds)}']
    return [layer, "-where", where_kind(kinds)]


def holding(source, driver, names, kinds):
    """The layers among these that have any geometry of these kinds."""
    if driver in SQL_BACKED:
        return [n for n in names if any(count for _l, count, _k in layers_of(source, driver, *pick(driver, n, kinds)))]
    found = layers_of(source, driver, "-al", "-where", where_kind(kinds))
    return [name for name, count, _k in found if count and name in names]


def merge_layers(source, src_driver, names, tmp):
    """Every layer in one GeoJSON file, each feature saying which layer it was in."""
    features = []
    for index, name in enumerate(names):
        part = tmp / f"layer{index}.geojson"
        ogr2ogr("-if", src_driver, "-f", "GeoJSON", "-lco", "RFC7946=YES", str(part), str(source), name)
        with open(part, encoding="utf-8") as fh:
            for feature in json.load(fh)["features"]:
                properties = {k: v for k, v in (feature.get("properties") or {}).items() if v is not None}
                if len(names) > 1:
                    properties.setdefault("layer", name)
                feature["properties"] = properties
                features.append(feature)
        part.unlink()
    merged = tmp / "merged.geojson"
    with open(merged, "w", encoding="utf-8") as fh:
        json.dump({"type": "FeatureCollection", "features": features}, fh, ensure_ascii=False)
    return merged


def to_gpx(source, src_driver, target, tmp, names):
    """Points become waypoints, and lines and outlines become tracks."""
    split = tmp / "split.gpkg"
    wrote = False
    for name, kinds, shape in (
        ("waypoints", ("POINT", "MULTIPOINT"), ["-nlt", "POINT", "-explodecollections"]),
        ("tracks", ("LINESTRING", "MULTILINESTRING", "POLYGON", "MULTIPOLYGON"), ["-nlt", "MULTILINESTRING"]),
    ):
        for index, layer in enumerate(holding(source, src_driver, names, kinds)):
            ogr2ogr("-if", src_driver, "-f", "GPKG", *(["-update"] if wrote else []), *(["-append"] if index else []),
                    str(split), str(source), "-nln", name, *shape, *pick(src_driver, layer, kinds))
            wrote = True
    if not wrote:
        print("nothing here can go in a GPX file", file=sys.stderr)
        sys.exit(1)
    ogr2ogr("-f", "GPX", "-dsco", "GPX_USE_EXTENSIONS=YES", str(target), str(split))


def split_by_kind(source, src_driver, names):
    """[(layer, new name, family, geometry types)]: one entry for each kind of geometry in each layer."""
    found = []
    for family, kinds in FAMILIES:
        found += [(name, family, kinds) for name in holding(source, src_driver, names, kinds)]
    layers = [name for name, _family, _kinds in found]
    parts = []
    for name, family, kinds in found:
        if len(set(layers)) == 1:
            new = family
        else:
            new = f"{name}_{family}" if layers.count(name) > 1 else name
        parts.append((name, new, family, kinds))
    return parts


def to_shapefiles(source, src_driver, target, parts):
    """One shapefile for each kind of geometry, since one can't hold more than one."""
    for layer, name, _family, kinds in parts:
        ogr2ogr("-if", src_driver, "-f", "ESRI Shapefile", "-lco", "ENCODING=UTF-8", str(target.parent / f"{name}.shp"),
                str(source), *pick(src_driver, layer, kinds))


def to_filegdb(source, src_driver, target, parts):
    """A File Geodatabase layer has one stated kind of geometry, and counts its features from 1."""
    alone = len(parts) == 1
    for index, (layer, name, family, kinds) in enumerate(parts):
        ogr2ogr("-if", src_driver, "-f", "OpenFileGDB", *(["-update"] if index else []), str(target), str(source),
                "-nln", "map" if alone else name, "-nlt", GDB_TYPES[family], "-unsetFid", *pick(src_driver, layer, kinds))


def main():
    source, target, src_driver, dst_driver, tmp = sys.argv[1:6]
    source, target, tmp = Path(source), Path(target), Path(tmp) / f"vector-{os.getpid()}"
    tmp.mkdir(mode=0o700)
    layers = layers_of(source, src_driver)
    names = [name for name, count, _kind in layers if count]
    if src_driver == "GPX":
        # The *_points layers repeat every point of the routes and tracks.
        names = [n for n in names if not n.endswith("_points")] or names
    selected = names if layers else []

    merged = bool(selected) and len(selected) > 1 and dst_driver not in MANY_LAYERS
    if merged:
        source, src_driver, selected = merge_layers(source, src_driver, selected, tmp), "GeoJSON", []
        layers = layers_of(source, src_driver)
    present = [name for name, _count, _kind in layers if not selected or name in selected]
    mixed = any(is_mixed(kind) for name, _count, kind in layers if name in present)

    parts = []
    if dst_driver == "OpenFileGDB" or (dst_driver == "ESRI Shapefile" and mixed):
        parts = split_by_kind(source, src_driver, present)

    if dst_driver == "GPX" and mixed:
        to_gpx(source, src_driver, target, tmp, present)
    elif dst_driver == "ESRI Shapefile" and parts:
        to_shapefiles(source, src_driver, target, parts)
    elif dst_driver == "OpenFileGDB" and parts:
        to_filegdb(source, src_driver, target, parts)
    else:
        options = ["-lco", "ENCODING=UTF-8"] if dst_driver == "ESRI Shapefile" else []
        # The worker calls every upload "input", which would otherwise show up as the layer's name.
        if dst_driver != "ESRI Shapefile" and (merged or selected == ["input"]):
            options += ["-nln", "map"]
        if dst_driver == "MapInfo File":
            found = describe(source, src_driver)
            if len(found) == 1 and not found[0].get("fields"):
                options += ["-sql", f'SELECT CAST(FID AS integer) AS id FROM "{found[0]["name"]}"']
                selected = []
        ogr2ogr("-if", src_driver, "-f", dst_driver, *options, str(target), str(source), *selected)


main()
