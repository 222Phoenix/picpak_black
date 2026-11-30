#!/usr/bin/env python3

"""Create a 400x300 PicPak image from a public Google Photos shared album."""

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen

from PIL import Image, ImageOps

W, H = 400, 300
ROOT = Path(__file__).resolve().parent
OUT = ROOT / "docs" / "photos" / "latest.jpg"
ALBUM_URL = "https://photos.google.com/share/AF1QipNS5g7F5YcqpyA3r-G6gfoRUhVi4lEYkPyVYZ9a2dLrmUYhGirAtVJGL2xK9X5y5A?key=b3poaEpZRUhjMVZWZmZLLXB0aG5xYjN3VVZYWDhn"
USER_AGENT = "picpak-google-photos-github-action/1.0"

def fetch(url, accept="*/*"):
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urlopen(req, timeout=30) as response:
        return response.read()

def photo_urls(html):
    pattern = re.compile(rb"https://lh3\.googleusercontent\.com/pw/[^" + b'"\\\s]+' + rb"")
    found, seen = [], set()
    for match in pattern.finditer(html):
        base = match.group(0).decode("utf-8", "ignore")
        # Album HTML often embeds a thumbnail transform or query string.
        # Strip it so we can request a consistent full-size rendition below.
        base = base.split("?", 1)[0].split("=", 1)[0]
        if base not in seen:
            seen.add(base)
            found.append(base)
    return found

def main():
    html = fetch(ALBUM_URL, "text/html,application/xhtml+xml")
    urls = photo_urls(html)
    if not urls:
        raise RuntimeError("No Google Photos found; the album must be shared by link.")
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
    digest = hashlib.sha256(today.encode("utf-8")).digest()
    index = int.from_bytes(digest[:8], "big") % len(urls)
    raw = fetch(urls[index] + "=w1600-h1200", "image/*")
    source = ROOT / "docs" / "photos" / "source"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(raw)
    with Image.open(source) as src:
        src = ImageOps.exif_transpose(src).convert("RGB")
        fitted = ImageOps.contain(src, (W, H), method=Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (W, H), "white")
        canvas.paste(fitted, ((W-fitted.width)//2, (H-fitted.height)//2))
        canvas.save(OUT, "JPEG", quality=92, optimize=True)
    source.unlink(missing_ok=True)
    (ROOT / "docs" / "photos" / "latest.json").write_text(
        json.dumps({"date": today, "photo_count": len(urls), "selected_index": index, "source": "Google Photos shared album"}, indent=2) + "\n",
        encoding="utf-8")
    print(f"Selected Google Photos image {index + 1}/{len(urls)} for {today}")

if __name__ == "__main__":
    main()