"""NC county outlines for the app's map, read from the project's Census
cartographic boundary file (data/cb_2024_us_county_500k.zip).

A small shapefile reader is used so the app needs no geopandas install.
"""

import struct
import zipfile
from pathlib import Path

import numpy as np


def _simplify_ring(ring, tol):
    # A closed ring starts and ends on the same point, so split it at the point
    # farthest from the start and simplify the two halves separately.
    ring = np.asarray(ring)
    if len(ring) < 8:
        return ring.tolist()
    far = int(np.argmax(np.hypot(*(ring - ring[0]).T)))
    first = _simplify(ring[:far + 1], tol)
    second = _simplify(ring[far:], tol)
    return first[:-1] + second


def _simplify(points, tol):
    # Douglas-Peucker, enough to keep the page light.
    pts = np.asarray(points)
    if len(pts) < 4:
        return pts.tolist()
    keep = np.zeros(len(pts), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        seg = pts[b] - pts[a]
        rel = pts[a + 1:b] - pts[a]
        norm = np.hypot(*seg) or 1e-12
        d = np.abs(seg[0] * rel[:, 1] - seg[1] * rel[:, 0]) / norm
        i = int(np.argmax(d))
        if d[i] > tol:
            m = a + 1 + i
            keep[m] = True
            stack += [(a, m), (m, b)]
    return pts[keep].tolist()


def nc_county_outlines(county_zip: Path, state_fips="37", tol=0.005):
    if not county_zip.exists():
        return []
    with zipfile.ZipFile(county_zip) as z:
        shp = z.read(next(n for n in z.namelist() if n.endswith(".shp")))
        dbf = z.read(next(n for n in z.namelist() if n.endswith(".dbf")))

    n_rec, hdr_len, rec_len = struct.unpack("<IHH", dbf[4:12])
    fields, pos = [], 32
    while dbf[pos] != 0x0D:
        fields.append((dbf[pos:pos + 11].split(b"\x00")[0].decode(), dbf[pos + 16]))
        pos += 32
    records = []
    for i in range(n_rec):
        off = hdr_len + i * rec_len + 1
        rec = {}
        for name, length in fields:
            rec[name] = dbf[off:off + length].decode("latin-1").strip()
            off += length
        records.append(rec)

    counties, pos, i = [], 100, 0
    while pos < len(shp):
        clen = struct.unpack(">i", shp[pos + 4:pos + 8])[0]
        body = shp[pos + 8:pos + 8 + clen * 2]
        pos += 8 + clen * 2
        rec = records[i]
        i += 1
        if rec.get("STATEFP") != state_fips or struct.unpack("<i", body[:4])[0] != 5:
            continue
        n_parts, n_pts = struct.unpack("<ii", body[36:44])
        parts = list(struct.unpack(f"<{n_parts}i", body[44:44 + 4 * n_parts])) + [n_pts]
        start = 44 + 4 * n_parts
        coords = np.frombuffer(body[start:start + 16 * n_pts], "<f8").reshape(-1, 2)
        rings = []
        for a, b in zip(parts[:-1], parts[1:]):
            ring = _simplify_ring(coords[a:b], tol)
            if len(ring) >= 4:
                rings.append([[round(x, 3), round(y, 3)] for x, y in ring])
        counties.append({"name": rec.get("NAME", ""), "rings": rings})
    return counties
