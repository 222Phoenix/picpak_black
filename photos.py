#!/usr/bin/env python3
"""Select a random batch of photos from a public Google Photos shared album."""

import hashlib
import html
import json
import random
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from PIL import Image, ImageOps

W, H = 400, 300
BATCH_SIZE = 8
ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "docs" / "photos"
ALBUM_URL = "https://photos.google.com/share/AF1QipNS5g7F5YcqpyA3r-G6gfoRUhVi4lEYkPyVYZ9a2dLrmUYhGirAtVJGL2xK9X5y5A?key=b3poaEpZRUhjMVZWZmZLLXB0aG5xYjN3VVZYWDhn"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36"


def fetch(url, accept="*/*"):
    req = Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "Referer": "https://photos.google.com/",
    })
    with urlopen(req, timeout=30) as response:
        return response.read()


def photo_urls(page):
    # Google embeds URLs both as ordinary HTML and JSON-escaped strings.
    page = page.decode("utf-8", "replace")
    page = (page.replace(r"\/", "/")
                .replace(r"\u003d", "=")
                .replace(r"\u0026", "&")
                .replace("&amp;", "&"))
    page = html.unescape(page)
    pattern = re.compile(r"""https://lh3\.googleusercontent\.com/pw/[^\s"'<>\\]+""")
    found, seen = [], set()
    for match in pattern.finditer(page):
        url = match.group(0).rstrip("),;]")
        # Discard an HTML query string and any thumbnail transform already present.
        base = url.split("?", 1)[0].split("#", 1)[0].split("=", 1)[0]
        if base not in seen:
            seen.add(base)
            found.append(base)
    return found


def download_photo(base):
    # Try standard Google image-service transforms, then the unmodified URL.
    errors = []
    for suffix in ("=w1200-h900", "=w800-h600", "=s0", ""):
        url = base + suffix
        try:
            raw = fetch(url, "image/avif,image/webp,image/apng,image/*,*/*;q=0.8")
            with Image.open(BytesIO(raw)) as check:
                check.verify()
            return raw
        except (HTTPError, URLError, OSError, ValueError) as exc:
            errors.append(f"{suffix or '(original)'}: {exc}")
    raise RuntimeError("Google Photos rejected this image URL. Tried size variants: " + "; ".join(errors))


def save_fit(raw, destination):
    with Image.open(BytesIO(raw)) as src:
        src = ImageOps.exif_transpose(src).convert("RGB")
        fitted = ImageOps.contain(src, (W, H), method=Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (W, H), "white")
        canvas.paste(fitted, ((W - fitted.width) // 2, (H - fitted.height) // 2))
        canvas.save(destination, "JPEG", quality=92, optimize=True)


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    page = fetch(ALBUM_URL, "text/html,application/xhtml+xml")
    urls = photo_urls(page)
    if not urls:
        raise RuntimeError("No Google Photos image URLs found; confirm the album is shared by link.")

    # Shuffle on every workflow run, not once per calendar day.
    rng = random.SystemRandom()
    rng.shuffle(urls)
    selected = urls[:min(BATCH_SIZE, len(urls))]
    date = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
    manifest = []

    for number, url in enumerate(selected, start=1):
        raw = download_photo(url)
        filename = f"photo-{number:02d}.jpg"
        save_fit(raw, OUT_DIR / filename)
        manifest.append({
            "file": filename,
            "sha256": hashlib.sha256((OUT_DIR / filename).read_bytes()).hexdigest(),
        })
        print(f"Prepared photo {number}/{len(selected)}: {filename}")

    # Keep a convenient preview of the first photo.
    (OUT_DIR / "latest.jpg").write_bytes((OUT_DIR / manifest[0]["file"]).read_bytes())
    (OUT_DIR / "latest.json").write_text(
        json.dumps({
            "date": date,
            "album_photo_count": len(urls),
            "batch_size": len(manifest),
            "photos": manifest,
            "source": "Google Photos shared album",
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Prepared {len(manifest)} randomly ordered photos from {len(urls)} album URLs.")


if __name__ == "__main__":
    main()
