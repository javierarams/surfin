#!/usr/bin/env python3
"""render_maps.py - Satellite map of each spot in references/maps.json, for the report's cards.

Usage:
    python3 scripts/render_maps.py              # only the spots whose image is missing
    python3 scripts/render_maps.py --force la-mula valizas

Each map is Esri World Imagery at zoom 15, north up, centred on the spot's lat/lon in maps.json:
a 1024 px square of Web Mercator tiles (about 4 km a side in Uruguay), saved as an 800 px WebP in
assets/maps/<slug>.webp. Tiles are cached in ~/.cache/surf-forecast-uruguay/tiles (override the
folder with SURF_FORECAST_HOME). maps.json keeps, per spot, the point and where it came from; this
script fills in z, size and m_per_px (metres per pixel of the 1024 px frame).

Needs Pillow with WebP support. Not part of the daily report run: the images are committed.
"""

import argparse
import json
import math
import os
import sys
import subprocess
import time
from pathlib import Path

from PIL import Image

SKILL = Path(__file__).resolve().parent.parent
MAPS_JSON = SKILL / "references" / "maps.json"
OUT_DIR = SKILL / "assets" / "maps"
CACHE = Path(os.environ.get("SURF_FORECAST_HOME", Path.home() / ".cache" / "surf-forecast-uruguay")) / "tiles"
URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
Z = 15
SIZE = 1024
WEB_SIZE = 800
WEBP_QUALITY = 62


def world_px(lat: float, lon: float, z: int) -> tuple[float, float]:
    n = 256 * 2 ** z
    x = (lon + 180) / 360 * n
    s = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n
    return x, y


def tile(z: int, x: int, y: int) -> Image.Image:
    path = CACHE / f"{z}_{x}_{y}.jpg"
    if not path.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        for attempt in range(4):
            done = subprocess.run(["curl", "-sf", "--max-time", "30", "-A", "surfin-maps", "-o", str(path),
                                   URL.format(z=z, x=x, y=y)])
            if done.returncode == 0 and path.stat().st_size > 0:
                break
            if attempt == 3:
                raise SystemExit(f"Esri tile {z}/{x}/{y} could not be downloaded")
            time.sleep(2 * (attempt + 1))
        time.sleep(0.05)
    return Image.open(path).convert("RGB")


def render(lat: float, lon: float, out: Path, z: int = Z, size: int = SIZE) -> dict:
    cx, cy = world_px(lat, lon, z)
    x0, y0 = cx - size / 2, cy - size / 2
    tx0, ty0 = int(x0 // 256), int(y0 // 256)
    tx1, ty1 = int((x0 + size) // 256), int((y0 + size) // 256)
    big = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            big.paste(tile(z, tx, ty), ((tx - tx0) * 256, (ty - ty0) * 256))
    ox, oy = int(round(x0 - tx0 * 256)), int(round(y0 - ty0 * 256))
    img = big.crop((ox, oy, ox + size, oy + size)).resize((WEB_SIZE, WEB_SIZE), Image.LANCZOS)
    img.save(out, "WEBP", quality=WEBP_QUALITY, method=6)
    return {"z": z, "size": size, "m_per_px": round(156543.03392 * math.cos(math.radians(lat)) / 2 ** z, 4)}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--force", nargs="*", metavar="SLUG", help="Render these spots again")
    args = ap.parse_args(argv)
    maps = json.loads(MAPS_JSON.read_text())
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    force = set(args.force or [])
    for slug, entry in maps.items():
        out = OUT_DIR / f"{slug}.webp"
        if out.exists() and slug not in force:
            continue
        entry.update(render(entry["lat"], entry["lon"], out))
        print(f"{slug}: {out.stat().st_size // 1024} KB", file=sys.stderr)
    MAPS_JSON.write_text(json.dumps(maps, ensure_ascii=False, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
