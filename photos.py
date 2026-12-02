#!/usr/bin/env python3
"""Prepare every photo from a public Google Photos shared album."""

import hashlib
import html
import json
import os
import random
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import cv2
import numpy as np
from PIL import Image, ImageOps

W, H = 400, 300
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


def detect_subjects(src):
    """Return face and upright-person boxes in original-image coordinates."""
    width, height = src.size
    scale = min(1.0, 1200.0 / max(width, height))
    if scale < 1.0:
        analysis = cv2.resize(
            np.asarray(src), None, fx=scale, fy=scale,
            interpolation=cv2.INTER_AREA,
        )
    else:
        analysis = np.asarray(src)

    gray = cv2.cvtColor(analysis, cv2.COLOR_RGB2GRAY)
    scale_back = 1.0 / scale
    subjects = []

    # Face boxes receive the highest crop priority.
    face_cascades = (
        "haarcascade_frontalface_default.xml",
        "haarcascade_profileface.xml",
    )
    for cascade_name in face_cascades:
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + cascade_name)
        for view, mirrored in ((gray, False), (cv2.flip(gray, 1), True)):
            faces = cascade.detectMultiScale(
                view, scaleFactor=1.1, minNeighbors=5, minSize=(24, 24)
            )
            for x, y, box_w, box_h in faces:
                if mirrored:
                    x = gray.shape[1] - x - box_w
                subjects.append((
                    int(x * scale_back), int(y * scale_back),
                    int((x + box_w) * scale_back), int((y + box_h) * scale_back),
                    12.0, "face",
                ))

    # HOG's built-in person detector helps keep full bodies in frame.
    hog = cv2.HOGDescriptor()
    hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
    people, _weights = hog.detectMultiScale(
        analysis, winStride=(8, 8), padding=(8, 8), scale=1.05
    )
    for x, y, box_w, box_h in people:
        subjects.append((
            int(x * scale_back), int(y * scale_back),
            int((x + box_w) * scale_back), int((y + box_h) * scale_back),
            4.0, "person",
        ))
    return subjects


def choose_crop(src, subjects):
    """Choose a full-bleed 4:3 crop that keeps detected faces fully in frame."""
    width, height = src.size
    target_ratio = W / H

    if width / height > target_ratio:
        crop_w, crop_h = int(round(height * target_ratio)), height
        axis, crop_length, limit = "x", crop_w, width - crop_w
    else:
        crop_w, crop_h = width, int(round(width / target_ratio))
        axis, crop_length, limit = "y", crop_h, height - crop_h

    if limit <= 0:
        return (0, 0, width, height)

    # Expand face boxes before scoring so faces have breathing room.
    intervals = []
    for x0, y0, x1, y1, weight, kind in subjects:
        start, end = (x0, x1) if axis == "x" else (y0, y1)
        length = max(1, end - start)
        margin = max(8, int(round(length * 0.20))) if kind == "face" else int(round(length * 0.05))
        padded_start = max(0, start - margin)
        padded_end = min(width if axis == "x" else height, end + margin)
        intervals.append((padded_start, padded_end, weight, kind))

    # Evaluate every possible crop offset. The score is lexicographic:
    # keep the greatest number/weight of complete faces first, then maximize
    # face coverage, then body coverage, with a small center preference.
    def score(offset):
        full_face_weight = 0.0
        full_face_count = 0
        face_coverage = 0.0
        full_person_weight = 0.0
        person_coverage = 0.0

        for start, end, weight, kind in intervals:
            overlap = max(0, min(end, offset + crop_length) - max(start, offset))
            coverage = overlap / max(1, end - start)
            fully_inside = start >= offset and end <= offset + crop_length

            if kind == "face":
                if fully_inside:
                    full_face_weight += weight
                    full_face_count += 1
                face_coverage += weight * coverage
            else:
                if fully_inside:
                    full_person_weight += weight
                person_coverage += weight * coverage

        center_bias = 1 - abs(offset - limit / 2) / max(1, limit / 2)
        return (
            full_face_weight,
            full_face_count,
            face_coverage,
            full_person_weight,
            person_coverage,
            center_bias,
        )

    best = max(range(limit + 1), key=score)
    if axis == "x":
        return (best, 0, best + crop_w, height)
    return (0, best, width, best + crop_h)

def save_smart_crop(raw, destination):
    with Image.open(BytesIO(raw)) as image:
        src = ImageOps.exif_transpose(image).convert("RGB")
        subjects = detect_subjects(src)
        crop = choose_crop(src, subjects)
        framed = src.crop(crop).resize((W, H), Image.Resampling.LANCZOS)
        framed.save(destination, "JPEG", quality=94, optimize=True)
        return {
            "detected_faces": sum(1 for item in subjects if item[5] == "face"),
            "detected_people": sum(1 for item in subjects if item[5] == "person"),
            "crop_box": list(crop),
            "source_size": list(src.size),
        }


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    page = fetch(ALBUM_URL, "text/html,application/xhtml+xml")
    urls = photo_urls(page)
    if not urls:
        raise RuntimeError("No Google Photos image URLs found; confirm the album is shared by link.")

    # Choose five distinct photos from the complete album in a new random order.
    selected = random.SystemRandom().sample(urls, k=min(5, len(urls)))
    date = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
    run_id = os.environ.get("GITHUB_RUN_ID") or datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y%m%d%H%M%S")

    # Remove the previous run so stale photos cannot be uploaded again.
    for old_file in OUT_DIR.glob("photo-*.jpg"):
        old_file.unlink()

    manifest = []
    for number, url in enumerate(selected, start=1):
        raw = download_photo(url)
        filename = f"photo-{run_id}-{number:03d}.jpg"
        framing = save_smart_crop(raw, OUT_DIR / filename)
        manifest.append({
            "file": filename,
            "sha256": hashlib.sha256((OUT_DIR / filename).read_bytes()).hexdigest(),
            "framing": framing,
        })
        print(f"Prepared photo {number}/{len(selected)}: {filename}")

    # Keep convenient stable previews.
    (OUT_DIR / "latest.jpg").write_bytes((OUT_DIR / manifest[0]["file"]).read_bytes())
    (ROOT / "docs" / "gphotos.jpg").write_bytes((OUT_DIR / manifest[0]["file"]).read_bytes())
    (OUT_DIR / "latest.json").write_text(
        json.dumps({
            "date": date,
            "album_photo_count": len(urls),
            "photo_count": len(manifest),
            "photos": manifest,
            "source": "Google Photos shared album",
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Prepared all {len(manifest)} photos from {len(urls)} album URLs.")


if __name__ == "__main__":
    main()
