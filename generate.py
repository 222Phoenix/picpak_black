#!/usr/bin/env python3
"""
Generate a 400x300 PicPak weather card for Alameda, CA.

Uses the U.S. National Weather Service API (no API key required).
Rotates the bottom section across five daily-fact sources.
"""

import difflib
import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont

W, H = 400, 300
BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
PALE_YELLOW = (255, 247, 204)
RED = (220, 0, 0)
YELLOW = (255, 195, 0)

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "docs" / "weather.png"
FACT_HISTORY = ROOT / "fact_history.json"
DAILY_FACT = ROOT / "daily_fact.json"
FACT_HISTORY_LIMIT = 365
FACT_SIMILARITY_THRESHOLD = 0.88

USER_AGENT = "picpak-weather-github-action/1.0 (GitHub Actions)"
LAT, LON = 37.7652, -122.2416  # Alameda, CA


def get_json(url):
    """Fetch JSON with bounded retries for transient network/API failures."""
    import time

    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json"})
    last_error = None
    for attempt in range(4):
        try:
            with urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as exc:
            last_error = exc
            if attempt == 3:
                break
            delay = 2 ** (attempt + 1)
            print(f"GET {url} failed ({exc}); retrying in {delay}s")
            time.sleep(delay)
    raise RuntimeError(f"Could not fetch JSON after 4 attempts: {url}") from last_error


def nws_forecast():
    from zoneinfo import ZoneInfo

    point = get_json(f"https://api.weather.gov/points/{LAT},{LON}")
    forecast_url = point["properties"]["forecastHourly"]
    hourly = get_json(forecast_url)["properties"]["periods"]

    # Use the closest NWS hourly forecast to 8 AM, noon, and 9 PM
    # in Alameda local time. Do not require an arbitrary +/-2 hour window;
    # that can cause the same hourly period to be reused for multiple rows.
    pacific = ZoneInfo("America/Los_Angeles")
    today = datetime.now(pacific).date()
    wanted = {"morning": 8, "noon": 12, "night": 21}
    result = {}

    candidates = []
    for period in hourly:
        dt = datetime.fromisoformat(period["startTime"].replace("Z", "+00:00"))
        local = dt.astimezone(pacific)
        if local.date() == today:
            candidates.append((local.hour + local.minute / 60, period))

    if not candidates:
        raise RuntimeError("NWS hourly forecast contains no periods for today")

    for name, target in wanted.items():
        _, period = min(candidates, key=lambda x: abs(x[0] - target))
        result[name] = {
            "temp": period["temperature"],
            "unit": period["temperatureUnit"],
            "short": period["shortForecast"],
            "isDaytime": period["isDaytime"],
        }

    return result


def _short_fact(text, limit=220):
    text = clean_html(text)
    text = re.sub(r"\\s+", " ", text).strip()
    if len(text) > limit:
        # Keep a complete opening sentence when possible.
        sentence = re.split(r"(?<=[.!?])\\s+", text, maxsplit=1)[0].strip()
        text = sentence if 45 <= len(sentence) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"
    return text


def daily_fact_candidates():
    """Read Daily Facts RSS feeds only; never treat page headings as facts."""
    import xml.etree.ElementTree as ET

    rss_urls = [
        "https://www.todaysdailyfact.com/rss.xml",
        "https://www.todaysdailyfact.com/feed.xml",
        "https://www.todaysdailyfact.com/rss",
    ]
    for url in rss_urls:
        try:
            root = ET.fromstring(fetch_text(url))
            candidates = []
            for item in root.findall(".//item"):
                title = clean_html(item.findtext("title") or "")
                description = clean_html(item.findtext("description") or "")
                fact = _short_fact(description or title)
                # Reject category/source labels and other non-fact metadata.
                if not fact or "source:" in fact.casefold() or len(fact) < 35:
                    continue
                candidates.append({"text": fact, "author": "Daily Facts", "source": "Daily Facts"})
            if candidates:
                return candidates
        except Exception:
            continue

    # Let choose_fresh_fact() try the other configured fact providers.
    raise RuntimeError("Daily Facts RSS feeds contained no usable entries")


def fun_fact_of_the_day_candidates():
    """Read the site's published RSS feed, newest entries first."""
    import xml.etree.ElementTree as ET

    root = ET.fromstring(fetch_text("https://funfactoftheday.org/feed.xml"))
    candidates = []
    for item in root.findall(".//item"):
        title = clean_html(item.findtext("title") or "")
        description = clean_html(item.findtext("description") or "")
        fact = _short_fact(description or title)
        if fact:
            candidates.append({"text": fact, "author": "Fun Fact of the Day", "source": "Fun Fact of the Day"})
    if not candidates:
        raise RuntimeError("Fun Fact of the Day RSS feed contained no usable facts")
    return candidates


def who_knew_daily_candidates():
    """Use the daily archive; it exposes today's and recent sourced facts."""
    from html.parser import HTMLParser

    class HeadingParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.in_heading = False
            self.parts = []
            self.facts = []

        def handle_starttag(self, tag, attrs):
            if tag.lower() in ("h2", "h3"):
                self.in_heading = True
                self.parts = []

        def handle_endtag(self, tag):
            if tag.lower() in ("h2", "h3") and self.in_heading:
                value = _short_fact(" ".join(self.parts))
                if value:
                    self.facts.append(value)
                self.in_heading = False
                self.parts = []

        def handle_data(self, data):
            if self.in_heading:
                self.parts.append(data)

    parser = HeadingParser()
    parser.feed(fetch_text("https://whoknewdaily.com/daily/"))
    candidates = []
    for fact in parser.facts:
        if len(fact) >= 35 and fact.lower() not in {"fact of the day", "browse by month", "the last two weeks"}:
            candidates.append({"text": fact, "author": "Who Knew Daily", "source": "Who Knew Daily"})
    if not candidates:
        raise RuntimeError("Who Knew Daily archive contained no usable facts")
    return candidates


def dailyfacts_org_candidates():
    """Fetch a random fact from DailyFacts.org's random-fact page."""
    from html.parser import HTMLParser

    class ParagraphParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.in_text = False
            self.parts = []
            self.paragraphs = []

        def handle_starttag(self, tag, attrs):
            if tag.lower() in ("p", "h2", "h3"):
                self.in_text = True
                self.parts = []

        def handle_endtag(self, tag):
            if tag.lower() in ("p", "h2", "h3") and self.in_text:
                value = _short_fact(" ".join(self.parts))
                if value:
                    self.paragraphs.append(value)
                self.in_text = False
                self.parts = []

        def handle_data(self, data):
            if self.in_text:
                self.parts.append(data)

    parser = ParagraphParser()
    parser.feed(fetch_text("https://dailyfacts.org/random"))
    excluded = ("discover amazing facts", "facts learned today", "browse categories", "random facts")
    candidates = []
    for fact in parser.paragraphs:
        if len(fact) >= 45 and not any(x in fact.lower() for x in excluded):
            candidates.append({"text": fact, "author": "DailyFacts.org", "source": "DailyFacts.org"})
    if not candidates:
        raise RuntimeError("DailyFacts.org random page contained no usable fact")
    return candidates


def dumb_apis_fact_candidates():
    """Fetch a random curated fact from the no-key Dumb APIs endpoint."""
    data = get_json("https://dumbapis.com/fact")
    fact = _short_fact(data.get("fact", ""))
    if not fact:
        raise RuntimeError("Dumb APIs returned an empty fact")
    return [{"text": fact, "author": "Dumb APIs", "source": "Dumb APIs"}]


def normalize_fact(text):
    """Normalize punctuation/spacing so cosmetic changes do not evade dedupe."""
    value = unicodedata.normalize("NFKD", str(text)).casefold()
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def fact_fingerprint(text):
    return hashlib.sha256(normalize_fact(text).encode("utf-8")).hexdigest()


def load_fact_history():
    if not FACT_HISTORY.exists():
        return []
    try:
        data = json.loads(FACT_HISTORY.read_text(encoding="utf-8"))
        entries = data.get("facts", []) if isinstance(data, dict) else []
        return entries if isinstance(entries, list) else []
    except (OSError, json.JSONDecodeError):
        # Do not silently overwrite a damaged history file.
        raise RuntimeError(f"Could not read fact history: {FACT_HISTORY}")


def is_duplicate_fact(candidate, history):
    text = candidate["text"]
    normalized = normalize_fact(text)
    if not normalized:
        return True
    fingerprint = fact_fingerprint(text)
    for old in history:
        old_text = old.get("text", "")
        if old.get("sha256") == fingerprint:
            return True
        old_normalized = normalize_fact(old_text)
        if not old_normalized:
            continue
        # Sequence similarity catches minor rewrites/reordering.
        if difflib.SequenceMatcher(None, normalized, old_normalized).ratio() >= FACT_SIMILARITY_THRESHOLD:
            return True
        # Token overlap catches short paraphrases where sequence order differs.
        new_words, old_words = set(normalized.split()), set(old_normalized.split())
        if min(len(new_words), len(old_words)) >= 6:
            overlap = len(new_words & old_words) / len(new_words | old_words)
            if overlap >= 0.82:
                return True
    return False


FACT_SOURCES = [
    ("Daily Facts", daily_fact_candidates),
    ("Fun Fact of the Day", fun_fact_of_the_day_candidates),
    ("Who Knew Daily", who_knew_daily_candidates),
    ("DailyFacts.org", dailyfacts_org_candidates),
    ("Dumb APIs", dumb_apis_fact_candidates),
]


def choose_fresh_fact():
    """Reuse today's persisted fact; select and persist a new one only once per date."""
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    today_text = today.isoformat()

    # A prior run may have generated the card but failed during deployment.
    # Reuse its fact so every retry for this Pacific date produces the same card.
    if DAILY_FACT.exists():
        try:
            saved = json.loads(DAILY_FACT.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Could not read daily fact: {DAILY_FACT}") from exc
        if saved.get("date") == today_text and isinstance(saved.get("fact"), dict):
            candidate = saved["fact"]
            if candidate.get("text"):
                print(f"Reusing saved daily fact for {today_text}: {candidate['text']}")
                return "fact", candidate

    history = load_fact_history()
    first = today.toordinal() % len(FACT_SOURCES)
    errors = []

    # Start with today's source, then try every other source in rotation order.
    for offset in range(len(FACT_SOURCES)):
        source_name, fetch_candidates = FACT_SOURCES[(first + offset) % len(FACT_SOURCES)]
        try:
            candidates = fetch_candidates()
        except Exception as exc:
            errors.append(f"{source_name}: {exc}")
            continue

        for candidate in candidates:
            if is_duplicate_fact(candidate, history):
                continue
            candidate["date"] = today_text
            candidate["sha256"] = fact_fingerprint(candidate["text"])
            history.append(candidate)
            history = history[-FACT_HISTORY_LIMIT:]
            FACT_HISTORY.write_text(
                json.dumps({"version": 1, "facts": history}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            DAILY_FACT.write_text(
                json.dumps({"date": today_text, "fact": candidate}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print(f"Selected and saved daily fact for {today_text}: {candidate['text']}")
            return "fact", candidate

    detail = "; ".join(errors)
    raise RuntimeError("No unused fact found in any configured source. " + detail)


def load_content():
    return choose_fresh_fact()


def fetch_text(url):
    """Fetch text with bounded retries for transient network/API failures."""
    import time

    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/rss+xml,application/xml"})
    last_error = None
    for attempt in range(4):
        try:
            with urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as exc:
            last_error = exc
            if attempt == 3:
                break
            delay = 2 ** (attempt + 1)
            print(f"GET {url} failed ({exc}); retrying in {delay}s")
            time.sleep(delay)
    raise RuntimeError(f"Could not fetch text after 4 attempts: {url}") from last_error


def clean_html(value):
    value = re.sub(r"<[^>]+>", "", value)
    return unescape(" ".join(value.split())).strip()




def font(size, bold=False):
    # GitHub Ubuntu runners provide DejaVu Sans. For a specific Roboto build,
    # place a Roboto TTF at fonts/Roboto-Bold.ttf and fonts/Roboto-Regular.ttf.
    candidates = [
        ROOT / "fonts" / ("Roboto-Bold.ttf" if bold else "Roboto-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
             else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    for p in candidates:
        if p.exists():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()


def fit_text(draw, text, max_width, start_size, bold=True, min_size=10):
    size = start_size
    while size >= min_size:
        f = font(size, bold)
        if draw.textbbox((0, 0), text, font=f)[2] <= max_width:
            return f
        size -= 1
    return font(min_size, bold)


def weather_icon(draw, x, y, kind, scale=1):
    # Small four-color icons designed specifically for the 400x300 card.
    r = int(17 * scale)
    if "sun" in kind.lower() or "clear" in kind.lower():
        draw.ellipse((x-r, y-r, x+r, y+r), fill=YELLOW, outline=BLACK, width=max(1, int(2*scale)))
        for dx, dy in [(0,-27),(0,27),(-27,0),(27,0),(-19,-19),(19,-19),(-19,19),(19,19)]:
            draw.line((x+dx*.8, y+dy*.8, x+dx, y+dy), fill=YELLOW, width=max(2,int(4*scale)))
    elif "night" in kind.lower():
        draw.pieslice((x-r, y-r, x+r, y+r), 60, 300, fill=YELLOW, outline=BLACK, width=2)
        draw.ellipse((x-3, y-r-1, x+r+12, y+5), fill=WHITE)
    else:
        # Cloud, optionally with sun behind it.
        if "partly" in kind.lower() or "mostly" in kind.lower():
            draw.ellipse((x-20, y-23, x+10, y+7), fill=YELLOW, outline=BLACK, width=2)
        draw.ellipse((x-28, y-4, x+2, y+18), fill=WHITE, outline=BLACK, width=2)
        draw.ellipse((x-10, y-17, x+20, y+18), fill=WHITE, outline=BLACK, width=2)
        draw.rounded_rectangle((x-30, y+1, x+25, y+21), radius=10, fill=WHITE, outline=BLACK, width=2)


def icon_kind(period, short):
    s = short.lower()
    if period == "night":
        if "clear" in s:
            return "night"
        if "partly" in s or "mostly" in s:
            return "night-cloud"
    if "sunny" in s or "clear" in s:
        return "sunny"
    if "partly" in s or "mostly" in s:
        return "partly cloudy"
    return "cloudy"


def draw_card(forecast, mode, content):
    img = Image.new("RGB", (W, H), PALE_YELLOW)
    d = ImageDraw.Draw(img)

    # Header
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("America/Los_Angeles"))
    date_text = now.strftime("%A  %m/%d/%y")
    f = fit_text(d, date_text, 370, 31, True, 22)
    box = d.textbbox((0, 0), date_text, font=f)
    d.text(((W-(box[2]-box[0]))/2, 8), date_text, fill=BLACK, font=f)
    d.line((8, 54, 392, 54), fill=BLACK, width=3)

    # Three equal forecast columns, defined by two vertical divider lines.
    # The dividers connect the header and lower horizontal rules to form the
    # three boxes without separate rounded rectangles.
    columns = [
        ("Morning", "morning", 8, 136),
        ("Noon", "noon", 136, 264),
        ("Night", "night", 264, 392),
    ]
    for label, key, left, right in columns:
        p = forecast[key]
        cx = (left + right) // 2

        # Period label
        lf = fit_text(d, label, right-left-12, 15, True, 11)
        lb = d.textbbox((0, 0), label, font=lf)
        d.text((cx-(lb[2]-lb[0])/2, 61), label, fill=BLACK, font=lf)

        # Weather icon centered in its own column
        weather_icon(d, cx, 109, icon_kind(key, p["short"]), 0.82)

        # Prominent centered temperature
        temp_text = f'{p["temp"]}°{p["unit"]}'
        tf = fit_text(d, temp_text, right-left-12, 25, True, 17)
        tb = d.textbbox((0, 0), temp_text, font=tf)
        d.text((cx-(tb[2]-tb[0])/2, 142), temp_text, fill=BLACK, font=tf)

        # Use a larger condition label, wrapping to at most two centered lines.
        # Choose the largest font that keeps every word inside this forecast column.
        condition_width = right-left-14
        words = p["short"].split()
        sf = font(14, False)
        desc_lines = []
        for size in range(14, 8, -1):
            candidate_font = font(size, False)
            candidate_lines = []
            line = ""
            fits = True
            for word in words:
                if d.textlength(word, font=candidate_font) > condition_width:
                    fits = False
                    break
                trial = (line + " " + word).strip()
                if d.textlength(trial, font=candidate_font) <= condition_width:
                    line = trial
                else:
                    if line:
                        candidate_lines.append(line)
                    line = word
            if line:
                candidate_lines.append(line)
            if fits and len(candidate_lines) <= 2:
                sf = candidate_font
                desc_lines = candidate_lines
                break
        if not desc_lines:
            # Last-resort fallback for unusually long NWS descriptions.
            sf = font(9, False)
            desc_lines = [p["short"][:24]]
        for i, desc in enumerate(desc_lines):
            dw = d.textlength(desc, font=sf)
            d.text((cx-dw/2, 174+i*16), desc, fill=BLACK, font=sf)

    # Two dividers connect the header and lower horizontal rules.
    d.line((136, 54, 136, 222), fill=BLACK, width=2)
    d.line((264, 54, 264, 222), fill=BLACK, width=2)
    d.line((8, 222, 392, 222), fill=BLACK, width=3)

    # All content types share the same centered body layout and typography.
    parts = [content["text"]]
    if content.get("author"):
        parts.append(f'— {content["author"]}')

    # Wrap each joke/question/answer independently and use the largest font
    # that fits in the available bottom area.
    def wrap_part(text, face, max_width):
        words = str(text).replace("\\n", " ").split()
        wrapped = []
        line = ""
        for word in words:
            trial = (line + " " + word).strip()
            if d.textlength(trial, font=face) <= max_width:
                line = trial
                continue
            if line:
                wrapped.append(line)
                line = ""
            # Split a single overlong token rather than letting it overflow.
            piece = ""
            for char in word:
                candidate = piece + char
                if piece and d.textlength(candidate, font=face) > max_width:
                    wrapped.append(piece)
                    piece = char
                else:
                    piece = candidate
            line = piece
        if line:
            wrapped.append(line)
        return wrapped

    available_top, available_bottom = 228, 297
    max_width = 372
    body_font = font(22, True)
    lines = []
    for size in range(22, 9, -1):
        candidate_font = font(size, True)
        candidate_lines = []
        for part in parts:
            candidate_lines.extend(wrap_part(part, candidate_font, max_width))
        line_height = size + 3
        if len(candidate_lines) * line_height <= available_bottom - available_top:
            body_font = candidate_font
            lines = candidate_lines
            break
    if not lines:
        body_font = font(10, True)
        lines = []
        for part in parts:
            lines.extend(wrap_part(part, body_font, max_width))

    line_height = body_font.size + 3
    total_height = len(lines) * line_height
    y = available_top + max(0, (available_bottom - available_top - total_height) // 2)
    for line in lines:
        text_width = d.textlength(line, font=body_font)
        x = (W - text_width) / 2
        d.text((x, y), line, fill=BLACK, font=body_font)
        y += line_height

    return img


def main():
    forecast = nws_forecast()
    mode, content = load_content()
    img = draw_card(forecast, mode, content)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, "PNG", optimize=True)
    print(f"Wrote {OUT} using {mode}: {content}")


if __name__ == "__main__":
    main()
