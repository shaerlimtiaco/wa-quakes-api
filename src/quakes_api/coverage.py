"""quakes-coverage: map which elevation data exists across Puget Sound.

Uses Fetchez (CIRES/NOAA's open-source data discovery tool) to search many public
elevation and bathymetry sources over the region *without downloading anything*.
Each search result carries the footprint of the file it describes, so the results
become a coverage map: which sources have data where.

Examples:
    quakes-coverage build                    (search every source, write data/coverage/)
    quakes-coverage build --sources wadnr nasadem
    quakes-coverage build --region -123.4 -121.9 46.9 48.5 --out data/coverage
    quakes-coverage web                      (make the small map layer in web/data/)

Writes:
    coverage.geojson      one footprint per file found, clipped to the region
    coverage_summary.csv  per source: files found, files with a footprint,
                          area covered (km2, measured on the ellipsoid) and percent of the region

Fetchez is optional for the API, so install it only where you build coverage:
    pip install -e ".[coverage]"
"""

import argparse
import csv
import json
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd
from pyproj import Geod
from shapely.geometry import box, shape
from shapely.ops import unary_union

# west, east, south, north (WGS 84). Covers Puget Sound from Olympia to the San Juans.
PUGET_SOUND = (-123.4, -121.9, 46.9, 48.5)

# Fetchez module name -> (label, what it holds). All of these report a footprint
# for each file during discovery and need no login.
SOURCES = {
    "wadnr": ("WA DNR lidar", "land"),
    "tnm": ("USGS 3DEP (The National Map)", "land"),
    "dav": ("NOAA Digital Coast lidar", "coast"),
    "multibeam": ("NOAA multibeam bathymetry", "seafloor"),  # lists files, no outlines
    "nos_hydro": ("NOAA hydrographic surveys", "seafloor"),
    "charts": ("NOAA nautical charts", "seafloor"),
    "copernicus": ("Copernicus DEM", "global"),
    "nasadem": ("NASADEM", "global"),
    "etopo": ("ETOPO 2022", "global"),
}

GEOD = Geod(ellps="WGS84")


def geodesic_area_km2(geometry):
    """Area of a lon/lat geometry in km2, measured on the WGS 84 ellipsoid.

    Degrees aren't a fixed size (a degree of longitude shrinks toward the poles),
    so area in "square degrees" would be wrong. pyproj's Geod measures on the
    curved Earth instead.
    """
    if geometry is None or geometry.is_empty:
        return 0.0
    area_m2, _perimeter = GEOD.geometry_area_perimeter(geometry)
    return abs(area_m2) / 1e6


def discover(module, region, workdir):
    """Search one Fetchez source without downloading. Returns the inventory path.

    Fetchez's "inventory" hook writes every discovered entry, with its footprint,
    to a GeoJSON file; `dry_run=True` stops before any download.
    """
    import fetchez  # optional dependency: only needed to build coverage

    workdir = Path(workdir)
    inventory = workdir / "inventory" / f"{module}.geojson"
    inventory.parent.mkdir(parents=True, exist_ok=True)
    west, east, south, north = region
    fetchez.get(
        module,
        region=[west, east, south, north],
        dry_run=True,
        outdir=str(workdir / "cache"),
        hooks=[f"inventory:output={inventory.as_posix()}"],
        ignore_failures=True,
        verbose=False,
    )
    return inventory


def read_footprints(inventory, module):
    """Read one inventory file. Returns (files found, GeoDataFrame of footprints)."""
    inventory = Path(inventory)
    if not inventory.exists():
        return 0, _empty()
    features = json.loads(inventory.read_text(encoding="utf-8")).get("features", [])
    label, holds = SOURCES.get(module, (module, ""))
    rows = []
    for feature in features:
        geom = feature.get("geometry")
        if not geom:
            continue
        props = feature.get("properties") or {}
        kind = props.get("geometry_kind") or ""
        try:
            meta = json.loads(props.get("metadata_json") or "{}")
        except (TypeError, ValueError):
            meta = {}
        # Fetchez keeps a module's own notes under "metadata" (WA DNR flags its
        # project rectangles there with geometry_is_bbox).
        notes = meta.get("metadata", {}) if isinstance(meta, dict) else {}
        is_box = isinstance(notes, dict) and notes.get("geometry_is_bbox")
        if not kind and (is_box or (isinstance(meta, dict) and meta.get("geometry_is_bbox"))):
            kind = "bounding_box"
        rows.append(
            {
                "source": module,
                "label": label,
                "holds": holds,
                "filename": props.get("filename") or "",
                "url": props.get("url") or "",
                "geometry_kind": kind or "unknown",
                "geometry": shape(geom),
            }
        )
    if not rows:
        return len(features), _empty()
    return len(features), gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326")


def clip_to_region(footprints, region):
    """Keep only the part of each footprint inside the region; drop what falls outside."""
    if footprints.empty:
        return footprints
    area = box(region[0], region[2], region[1], region[3])
    clipped = footprints.copy()
    clipped["geometry"] = clipped.geometry.intersection(area)
    return clipped[~clipped.geometry.is_empty].reset_index(drop=True)


def summarize(footprints, counts, region):
    """One row per source: files found, files with a footprint, area and percent covered.

    Footprints overlap (many lidar tiles share edges, global tiles repeat), so a
    source's area is measured on the union of its footprints, never their sum.
    """
    region_km2 = geodesic_area_km2(box(region[0], region[2], region[1], region[3]))
    rows = []
    for module, found in counts.items():
        label, holds = SOURCES.get(module, (module, ""))
        mine = footprints[footprints["source"] == module] if not footprints.empty else footprints
        covered = geodesic_area_km2(unary_union(list(mine.geometry))) if len(mine) else 0.0
        kinds = sorted(set(mine["geometry_kind"])) if len(mine) else []
        rows.append(
            {
                "source": module,
                "label": label,
                "holds": holds,
                "files_found": found,
                "files_with_footprint": len(mine),
                "shape": "+".join(kinds),
                "area_km2": round(covered, 1),
                "pct_of_region": round(100 * covered / region_km2, 1) if region_km2 else 0.0,
            }
        )
    return rows


def build(region, out, sources, workdir=None):
    """Search each source, then write coverage.geojson and coverage_summary.csv."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    workdir = Path(workdir) if workdir else out / "work"
    frames, counts, failed = [], {}, []
    for module in sources:
        print(f"Searching {module} ({SOURCES.get(module, (module,))[0]}) ...", flush=True)
        try:
            inventory = discover(module, region, workdir)
        except Exception as exc:  # one broken source shouldn't stop the rest
            print(f"  skipped: {exc}", flush=True)
            failed.append(module)
            continue
        found, footprints = read_footprints(inventory, module)
        footprints = clip_to_region(footprints, region)
        counts[module] = found
        frames.append(footprints)
        print(f"  {found} files found, {len(footprints)} with a footprint here", flush=True)

    frames = [f for f in frames if not f.empty]
    footprints = (
        gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs="EPSG:4326")
        if frames
        else _empty()
    )
    footprints.to_file(out / "coverage.geojson", driver="GeoJSON")
    rows = summarize(footprints, counts, region)
    with open(out / "coverage_summary.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "source",
                "label",
                "holds",
                "files_found",
                "files_with_footprint",
                "shape",
                "area_km2",
                "pct_of_region",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)
    return footprints, rows, failed


# The global grids (Copernicus, NASADEM, ETOPO) cover every inch of the region, so on
# a map they'd just be one big square. The web layer shows the sources that vary.
WEB_SOURCES = ["wadnr", "tnm", "dav", "nos_hydro", "charts", "multibeam"]


def web_layer(coverage_dir="data/coverage", out="web/data/coverage.geojson", tolerance=0.002):
    """Merge each source's footprints into one outline and write a small GeoJSON for the map.

    One shape per source keeps the file small enough to load in a browser (thousands of
    lidar tiles become one outline). `tolerance` simplifies edges by about 200 m, which
    doesn't change the picture at regional zoom. Each feature carries the summary numbers.
    """
    coverage_dir, out = Path(coverage_dir), Path(out)
    footprints = gpd.read_file(coverage_dir / "coverage.geojson")
    with open(coverage_dir / "coverage_summary.csv", newline="", encoding="utf-8") as fh:
        summary = {row["source"]: row for row in csv.DictReader(fh)}

    rows = []
    for module in WEB_SOURCES:
        mine = footprints[footprints["source"] == module] if len(footprints) else footprints
        if not len(mine):
            continue
        outline = unary_union(list(mine.geometry)).simplify(tolerance, preserve_topology=True)
        info = summary.get(module, {})
        label, holds = SOURCES.get(module, (module, ""))
        rows.append(
            {
                "source": module,
                "label": label,
                "holds": holds,
                "files": int(info.get("files_with_footprint") or len(mine)),
                "shape": info.get("shape", ""),
                "pct_of_region": float(info.get("pct_of_region") or 0),
                "geometry": outline,
            }
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    layer = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326") if rows else _empty()
    layer.to_file(out, driver="GeoJSON", COORDINATE_PRECISION=5)
    return layer


def _empty():
    return gpd.GeoDataFrame(
        {
            "source": pd.Series(dtype=str),
            "label": pd.Series(dtype=str),
            "holds": pd.Series(dtype=str),
            "filename": pd.Series(dtype=str),
            "url": pd.Series(dtype=str),
            "geometry_kind": pd.Series(dtype=str),
        },
        geometry=gpd.GeoSeries([], crs="EPSG:4326"),
        crs="EPSG:4326",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(prog="quakes-coverage", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="search the sources and write the coverage files")
    b.add_argument(
        "--region", nargs=4, type=float, metavar=("W", "E", "S", "N"), default=PUGET_SOUND
    )
    b.add_argument("--sources", nargs="+", default=list(SOURCES), choices=list(SOURCES))
    b.add_argument("--out", default="data/coverage")
    w = sub.add_parser("web", help="make the small coverage layer for the web map")
    w.add_argument("--coverage", default="data/coverage", help="folder that build wrote")
    w.add_argument("--out", default="web/data/coverage.geojson")
    args = parser.parse_args(argv)

    if args.command == "web":
        layer = web_layer(args.coverage, args.out)
        size_kb = Path(args.out).stat().st_size / 1024
        print(f"Wrote {args.out}: {len(layer)} sources, {size_kb:.0f} KB")
        return 0

    _footprints, rows, failed = build(tuple(args.region), args.out, args.sources)
    print()
    print(f"{'Source':30} {'Files':>6} {'w/ shape':>8} {'Shape':>13} {'km2':>9} {'% region':>9}")
    for row in rows:
        print(
            f"{row['label']:30} {row['files_found']:>6} {row['files_with_footprint']:>8} "
            f"{row['shape']:>13} {row['area_km2']:>9} {row['pct_of_region']:>9}"
        )
    print("\nShape: footprint = the file's real outline; bounding_box = a rectangle around it,")
    print("so its % can overstate coverage (e.g. a lidar project's box includes open water).")
    if failed:
        print(f"\nSkipped (error): {', '.join(failed)}")
    print(f"\nWrote {Path(args.out) / 'coverage.geojson'} and coverage_summary.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
