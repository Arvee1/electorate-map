#!/usr/bin/env python3
"""Build the data artefacts for the electorate-map Streamlit app.

This script downloads the official Australian Electoral Commission (AEC)
data for the 2025 federal election and produces two files in ``data/``:

    data/electorates.geojson   simplified division boundaries (WGS84)
    data/results.csv           per-division result attributes

The app itself only reads those two generated files.  Re-running this
script is optional (the generated files are committed), but it is kept
reproducible and documented here.

Build dependencies (not needed to *run* the app):
    pip install shapely

The shapefile is read with a small standard-library parser; shapely is
used only to simplify the boundaries in a topology-preserving way so the
GeoJSON stays valid and under 10 MB.

Sources (AEC, CC BY 4.0):
  Results   : https://results.aec.gov.au/31496/Website/Downloads/
  Boundaries: https://www.aec.gov.au/Electorates/gis/gis_datadownload.htm
              https://www.aec.gov.au/Electorates/files/2025/AUS-March-2025-esri.zip
"""
from __future__ import annotations

import csv
import json
import os
import struct
import sys
import urllib.request
import zipfile

EVENT_ID = "31496"
RESULTS_BASE = f"https://results.aec.gov.au/{EVENT_ID}/Website/Downloads/"
BOUNDARY_ZIP = "https://www.aec.gov.au/Electorates/files/2025/AUS-March-2025-esri.zip"

RESULTS_FILES = {
    "members_elected": f"HouseMembersElectedDownload-{EVENT_ID}.csv",
    "first_prefs": f"HouseFirstPrefsByCandidateByVoteTypeDownload-{EVENT_ID}.csv",
    "tcp": f"HouseTcpByCandidateByVoteTypeDownload-{EVENT_ID}.csv",
}

# Simplification tolerance in degrees (~1.1 km at these latitudes).  Chosen so
# the GeoJSON stays comfortably under the 10 MB budget while keeping every
# electorate recognisable.
SIMPLIFY_TOLERANCE = 0.001
COORD_PRECISION = 5  # decimal places (~1 m)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "build_cache")
DATA = os.path.join(ROOT, "data")


# --------------------------------------------------------------------------
# download helpers
# --------------------------------------------------------------------------
def fetch(url: str, dest: str) -> str:
    """Download *url* to *dest* unless it already exists."""
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    print(f"downloading {url}", file=sys.stderr)
    req = urllib.request.Request(url, headers={"User-Agent": "electorate-map/1.0"})
    with urllib.request.urlopen(req, timeout=300) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    return dest


def read_aec_csv(path: str) -> list[dict]:
    """Read an AEC CSV.

    These files start with a one-line description row followed by the real
    header row, so the description line is skipped.
    """
    with open(path, encoding="utf-8-sig") as f:
        r = csv.reader(f)
        next(r)  # description line
        header = next(r)
        return [dict(zip(header, row)) for row in r if row]


# --------------------------------------------------------------------------
# shapefile reader (standard library only)
# --------------------------------------------------------------------------
def _read_dbf(path: str) -> list[dict]:
    with open(path, "rb") as f:
        buf = f.read()
    num_records = struct.unpack("<I", buf[4:8])[0]
    header_size = struct.unpack("<H", buf[8:10])[0]
    record_size = struct.unpack("<H", buf[10:12])[0]

    fields, pos = [], 32
    while buf[pos] != 0x0D:
        spec = buf[pos:pos + 32]
        name = spec[:11].split(b"\x00")[0].decode("latin-1").strip()
        length = spec[16]
        fields.append((name, length))
        pos += 32

    records = []
    for i in range(num_records):
        off = header_size + i * record_size
        rec = buf[off:off + record_size]
        if rec[:1] == b"*":            # deleted record
            records.append({})
            continue
        p = 1
        out = {}
        for name, length in fields:
            out[name] = rec[p:p + length].decode("latin-1").strip()
            p += length
        records.append(out)
    return records


def _read_shp_polygons(path: str) -> list[list[list[tuple[float, float]]] | None]:
    """Return, for every record, a list of rings; each ring is a list of
    (lon, lat) tuples.  Only X/Y are read (Z/M are ignored)."""
    with open(path, "rb") as f:
        buf = f.read()

    polygons: list[list[list[tuple[float, float]]] | None] = []
    pos, n = 100, len(buf)      # skip the 100-byte file header
    while pos + 8 <= n:
        _rec_num, content_words = struct.unpack(">II", buf[pos:pos + 8])
        pos += 8
        end = pos + content_words * 2
        shape_type = struct.unpack("<i", buf[pos:pos + 4])[0]
        if shape_type == 0:                                   # null shape
            polygons.append(None)
            pos = end
            continue
        if shape_type not in (5, 15, 25):                     # Polygon / Z / M
            raise ValueError(f"unsupported shape type {shape_type}")

        num_parts, num_points = struct.unpack("<ii", buf[pos + 36:pos + 44])
        parts_off = pos + 44
        parts = struct.unpack(f"<{num_parts}i", buf[parts_off:parts_off + 4 * num_parts])
        pts_off = parts_off + 4 * num_parts
        coords = struct.unpack(f"<{2 * num_points}d",
                               buf[pts_off:pts_off + 16 * num_points])
        pts = [(coords[2 * i], coords[2 * i + 1]) for i in range(num_points)]

        rings = []
        for k, start in enumerate(parts):
            stop = parts[k + 1] if k + 1 < num_parts else num_points
            rings.append(pts[start:stop])
        polygons.append(rings)
        pos = end
    return polygons


# --------------------------------------------------------------------------
# geometry helpers
# --------------------------------------------------------------------------
def _signed_area(ring: list[tuple[float, float]]) -> float:
    a = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        a += x1 * y2 - x2 * y1
    return a / 2.0


def _point_in_ring(pt, ring) -> bool:
    x, y = pt
    inside = False
    closed = ring + ring[:1]
    for (x1, y1), (x2, y2) in zip(closed, closed[1:]):
        if (y1 > y) != (y2 > y):
            xin = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < xin:
                inside = not inside
    return inside


def _round_coords(obj):
    """Recursively round coordinates in a GeoJSON geometry mapping."""
    if isinstance(obj, (list, tuple)):
        if obj and isinstance(obj[0], (int, float)):
            return [round(float(c), COORD_PRECISION) for c in obj]
        return [_round_coords(o) for o in obj]
    return obj


def _rings_to_geometry(rings, tol):
    """Turn shapefile rings into a valid, simplified GeoJSON geometry.

    ESRI shapefiles encode ring orientation: exterior rings are clockwise
    (negative signed area) and holes are counter-clockwise.  The AEC March
    2025 boundaries follow this convention (5536 exterior rings, 9 holes).
    """
    from shapely.geometry import Polygon, mapping
    from shapely.ops import unary_union

    try:
        from shapely import make_valid
    except ImportError:                                   # shapely < 2.0
        from shapely.validation import make_valid

    prepared = []
    for ring in rings or []:
        r = list(ring)
        if len(r) > 1 and r[0] == r[-1]:
            r = r[:-1]
        if len(r) >= 3:
            prepared.append(r)

    exteriors = [r for r in prepared if _signed_area(r) < 0]
    holes = [r for r in prepared if _signed_area(r) >= 0]

    parts = []
    for ext in exteriors:
        my_holes = [h for h in holes if _point_in_ring(h[0], ext)]
        poly = Polygon(ext, my_holes)
        if not poly.is_valid:
            poly = make_valid(poly)
        parts.append(poly)
    if not parts:
        return None

    # Dissolve any nested/overlapping shells so adjacent islands do not
    # produce an invalid MultiPolygon.
    geom = unary_union(parts)
    if not geom.is_valid:
        geom = make_valid(geom)

    # Topology-preserving simplification keeps the geometry valid (a plain
    # Douglas-Peucker pass can introduce self-intersections).
    geom = geom.simplify(tol, preserve_topology=True)
    if not geom.is_valid:
        geom = make_valid(geom)
    if geom.is_empty:
        return None

    return _round_coords(mapping(geom))


# --------------------------------------------------------------------------
# build
# --------------------------------------------------------------------------
def _norm(name: str) -> str:
    """Normalise a division name for joining.

    The boundary shapefile and the results CSVs disagree on casing and
    punctuation for a few divisions (shapefile "Mcewen" / "O'connor" vs
    results "McEwen" / "O'Connor"), so compare on letters only.
    """
    return "".join(ch for ch in name.lower() if ch.isalpha())


def build_results(members, first_prefs, tcp) -> list[dict]:
    # division formal total, for first-preference percentages.  The AEC file
    # carries an "Informal" pseudo-candidate (CandidateID 999) per division;
    # it must not count towards the formal total.
    fp_totals: dict[str, int] = {}
    for row in first_prefs:
        if row.get("CandidateID") == "999" or row.get("Surname") == "Informal":
            continue
        fp_totals[row["DivisionID"]] = (
            fp_totals.get(row["DivisionID"], 0) + int(row["TotalVotes"] or 0)
        )

    fp_by_div: dict[str, list[dict]] = {}
    for row in first_prefs:
        fp_by_div.setdefault(row["DivisionID"], []).append(row)

    tcp_by_div: dict[str, list[dict]] = {}
    for row in tcp:
        tcp_by_div.setdefault(row["DivisionID"], []).append(row)

    out = []
    for m in members:
        did = m["DivisionID"]
        # elected member's first-preference vote and share
        winner_fp = next((r for r in fp_by_div.get(did, []) if r["Elected"] == "Y"), None)
        fp_votes = int(winner_fp["TotalVotes"]) if winner_fp else 0
        fp_pct = round(fp_votes / fp_totals[did] * 100, 2) if fp_totals.get(did) else 0.0
        # elected member's two-candidate-preferred vote and share
        winner_tcp = next((r for r in tcp_by_div.get(did, []) if r["Elected"] == "Y"), None)
        tcp_votes = int(winner_tcp["TotalVotes"]) if winner_tcp else 0
        tcp_total = sum(int(r["TotalVotes"] or 0) for r in tcp_by_div.get(did, []))
        tcp_pct = round(tcp_votes / tcp_total * 100, 2) if tcp_total else 0.0
        out.append({
            "DivisionID": did,
            "Division": m["DivisionNm"],
            "State": m["StateAb"],
            "Member": f'{m["GivenNm"]} {m["Surname"]}',
            "PartyAb": m["PartyAb"],
            "Party": m["PartyNm"],
            "FirstPrefVotes": fp_votes,
            "FirstPrefPct": fp_pct,
            "TcpVotes": tcp_votes,
            "TcpPct": tcp_pct,
        })
    out.sort(key=lambda r: (r["State"], r["Division"]))
    return out


def main() -> None:
    os.makedirs(CACHE, exist_ok=True)
    os.makedirs(DATA, exist_ok=True)

    paths = {k: fetch(RESULTS_BASE + fn, os.path.join(CACHE, fn))
             for k, fn in RESULTS_FILES.items()}
    zip_path = fetch(BOUNDARY_ZIP, os.path.join(CACHE, os.path.basename(BOUNDARY_ZIP)))

    members = read_aec_csv(paths["members_elected"])
    first_prefs = read_aec_csv(paths["first_prefs"])
    tcp = read_aec_csv(paths["tcp"])
    results = build_results(members, first_prefs, tcp)

    by_division: dict[str, dict] = {}
    for r in results:
        key = _norm(r["Division"])
        if key in by_division:
            raise SystemExit(f"duplicate division key: {r['Division']}")
        by_division[key] = r

    work = os.path.join(CACHE, "shp")
    if not os.path.exists(os.path.join(work, "AUS_ELB_region.shp")):
        with zipfile.ZipFile(zip_path) as z:
            os.makedirs(work, exist_ok=True)
            for name in z.namelist():
                if name.lower().endswith((".shp", ".dbf", ".prj", ".shx")):
                    z.extract(name, work)
    shp = os.path.join(work, "AUS_ELB_region.shp")
    if not os.path.exists(shp):        # in case the zip nests the files
        for root, _dirs, files in os.walk(work):
            if "AUS_ELB_region.shp" in files:
                shp = os.path.join(root, "AUS_ELB_region.shp")
                break
    shp_dir = os.path.dirname(shp)

    records = _read_dbf(os.path.join(shp_dir, "AUS_ELB_region.dbf"))
    polygons = _read_shp_polygons(shp)
    if len(records) != len(polygons):
        raise SystemExit(f"dbf/shp record mismatch: {len(records)} vs {len(polygons)}")

    features, problems = [], []
    for rec, rings in zip(records, polygons):
        name = rec.get("Elect_div")
        if not name:
            continue
        geom = _rings_to_geometry(rings, SIMPLIFY_TOLERANCE)
        if geom is None:
            problems.append(f"{name}: empty geometry")
            continue
        res = by_division.get(_norm(name))
        if res is None:
            problems.append(f"{name}: no matching result row")
            continue
        features.append({
            "type": "Feature",
            "properties": {
                "division": res["Division"],   # canonical AEC results spelling
                "state": res["State"],
                "party": res["PartyAb"],
            },
            "geometry": geom,
        })

    if problems:
        raise SystemExit("problems: " + "; ".join(problems))
    if len(features) != len(results):
        raise SystemExit(f"expected {len(results)} features, got {len(features)}")

    geojson_path = os.path.join(DATA, "electorates.geojson")
    with open(geojson_path, "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": features},
                  f, separators=(",", ":"))

    csv_path = os.path.join(DATA, "results.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0].keys()))
        w.writeheader()
        w.writerows(results)

    size = os.path.getsize(geojson_path)
    print(f"wrote {geojson_path}  ({size / 1024 / 1024:.2f} MB, "
          f"{len(features)} features)")
    print(f"wrote {csv_path}  ({len(results)} rows)")
    if size >= 10 * 1024 * 1024:
        raise SystemExit("GeoJSON exceeds the 10 MB budget")


if __name__ == "__main__":
    main()
