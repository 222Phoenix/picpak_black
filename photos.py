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
    # Improve Haar detection on unevenly lit and lower-contrast faces.
    gray = cv2.equalizeHist(gray)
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
                view, scaleFactor=1.08, minNeighbors=3, minSize=(20, 20)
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
    """Crop only when every detected face can remain fully inside the frame."""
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

    # Only face detections determine a crop. If no face is confidently found,
    # preserve the complete source image instead of risking a center crop
    # through someone's face.
    faces = [item for item in subjects if item[5] == "face"]
    if not faces:
        return (0, 0, width, height)

    intervals = []
    axis_size = width if axis == "x" else height
    for x0, y0, x1, y1, _weight, _kind in faces:
        face_start, face_end = (x0, x1) if axis == "x" else (y0, y1)
        margin = max(12, int(round((face_end - face_start) * 0.30)))
        intervals.append((
            max(0, face_start - margin),
            min(axis_size, face_end + margin),
        ))

    # Find offsets that contain every padded face. If the faces are too far
    # apart to fit in a single 4:3 crop, keep the entire photo instead.
    min_offset = max(0, max(face_end - crop_length for _face_start, face_end in intervals))
    max_offset = min(limit, min(face_start for face_start, _face_end in intervals))
    if min_offset > max_offset:
        return (0, 0, width, height)

    best = min(max(limit / 2, min_offset), max_offset)
    best = int(round(best))
    if axis == "x":
        return (best, 0, best + crop_w, height)
    return (0, best, width, best + crop_h)


def save_smart_crop(raw, destination):
    with Image.open(BytesIO(raw)) as image:
        src = ImageOps.exif_transpose(image).convert("RGB")
        subjects = detect_subjects(src)
        crop = choose_crop(src, subjects)
        cropped = src.crop(crop)
        if crop == (0, 0, src.width, src.height) and abs(src.width / src.height - W / H) > 0.001:
            # Safe fallback: show the whole photo with black letterboxing rather
            # than cutting off a face when detection is uncertain or faces
            # cannot all fit inside one 4:3 crop.
            fitted = ImageOps.contain(cropped, (W, H), Image.Resampling.LANCZOS)
            framed = Image.new("RGB", (W, H), "black")
            framed.paste(fitted, ((W - fitted.width) // 2, (H - fitted.height) // 2))
        else:
            framed = cropped.resize((W, H), Image.Resampling.LANCZOS)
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

    # Choose up to ten distinct photos from the complete album in a new random order.
    selected = random.SystemRandom().sample(urls, k=min(10, len(urls)))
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
