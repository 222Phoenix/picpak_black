#!/usr/bin/env python3
"""
Generate the refreshed 400x300 PicPak weather card for Alameda, CA.
Middle forecast period is centered on 2 PM Pacific.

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
PALE_YELLOW = (255, 255, 220)  # Pale yellow, simulated with sparse yellow/white pixels
RED = (255, 0, 0)
YELLOW = (255, 255, 0)  # PicPak palette yellow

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

    # Open-Meteo supplies hourly UV index values; NWS hourly periods
    # do not consistently include UV data.
    uv_data = get_json(
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={LAT}&longitude={LON}"
        "&hourly=uv_index&timezone=America%2FLos_Angeles&forecast_days=2"
    )
    uv_times = uv_data.get("hourly", {}).get("time", [])
    uv_values = uv_data.get("hourly", {}).get("uv_index", [])
    uv_by_time = dict(zip(uv_times, uv_values))

    # Use the closest NWS hourly forecast to 8 AM, noon, and 9 PM
    # in Alameda local time. Do not require an arbitrary +/-2 hour window;
    # that can cause the same hourly period to be reused for multiple rows.
    pacific = ZoneInfo("America/Los_Angeles")
    today = datetime.now(pacific).date()
    wanted = {"morning": 8, "noon": 14, "night": 21}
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
        period_local = datetime.fromisoformat(period["startTime"].replace("Z", "+00:00")).astimezone(pacific)
        uv_key = period_local.strftime("%Y-%m-%dT%H:00")
        result[name] = {
            "temp": period["temperature"],
            "unit": period["temperatureUnit"],
            "short": period["shortForecast"],
            "isDaytime": period["isDaytime"],
            "precip": (period.get("probabilityOfPrecipitation") or {}).get("value"),
            "uv": uv_by_time.get(uv_key),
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


def is_valid_fact(candidate):
    """Reject page chrome, marketing copy, and obvious non-factual filler."""
    if not isinstance(candidate, dict):
        return False
    text = clean_html(candidate.get("text", ""))
    normalized = normalize_fact(text)
    if len(text) < 35 or len(text) > 220 or len(normalized.split()) < 6:
        return False

    # These phrases describe the publisher or invite engagement; they are
    # not facts about the world. Keep this centralized so every provider and
    # persisted daily item receives the same validation.
    promotional_phrases = (
        "a new fact every day",
        "thousands more to explore",
        "whenever curiosity strikes",
        "discover amazing facts",
        "facts learned today",
        "browse categories",
        "browse our",
        "read more",
        "click here",
        "subscribe",
        "follow us",
        "join our",
        "welcome to",
        "explore our",
        "check out our",
        "sign up",
        "share this",
    )
    if any(phrase in normalized for phrase in promotional_phrases):
        return False
    if re.match(r"^(?:daily facts?|fun fact(?:s)?|fact of the day)\b", normalized):
        return False
    if text.startswith("#") or text.lower().startswith(("advertisement", "sponsored:")):
        return False
    return True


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
            if is_valid_fact(candidate):
                print(f"Reusing saved daily fact for {today_text}: {candidate['text']}")
                return "fact", candidate
            print(f"Discarding invalid saved daily fact for {today_text}: {candidate.get('text', '')}")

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
            if not is_valid_fact(candidate):
                print(f"Rejected non-fact from {source_name}: {candidate.get('text', '')}")
                continue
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
    """Draw compact BWRY icons for common NWS forecast conditions."""
    k = kind.lower()
    sw = max(1, int(2 * scale))

    def cloud():
        draw.ellipse((x-28*scale, y-4*scale, x+2*scale, y+18*scale), fill=WHITE, outline=BLACK, width=sw)
        draw.ellipse((x-10*scale, y-17*scale, x+20*scale, y+18*scale), fill=WHITE, outline=BLACK, width=sw)
        draw.rounded_rectangle((x-30*scale, y+1*scale, x+25*scale, y+21*scale),
                               radius=max(3, int(10*scale)), fill=WHITE, outline=BLACK, width=sw)

    def sun(cx, cy, radius):
        draw.ellipse((cx-radius, cy-radius, cx+radius, cy+radius), fill=YELLOW, outline=BLACK, width=sw)
        for dx, dy in [(0,-1),(0,1),(-1,0),(1,0),(-.7,-.7),(.7,-.7),(-.7,.7),(.7,.7)]:
            draw.line((cx+dx*(radius+2*scale), cy+dy*(radius+2*scale),
                       cx+dx*(radius+9*scale), cy+dy*(radius+9*scale)), fill=BLACK, width=max(1,int(2*scale)))

    if k == "sunny":
        sun(x, y, 15*scale)
    elif k == "night":
        r = 17*scale
        draw.ellipse((x-r,y-r,x+r,y+r), fill=YELLOW, outline=BLACK, width=sw)
        draw.ellipse((x-2*scale,y-r-2*scale,x+r+9*scale,y+5*scale), fill=PALE_YELLOW)
    elif k in ("partly", "night-cloud"):
        if k == "partly":
            sun(x-10*scale, y-9*scale, 12*scale)
        else:
            r = 12*scale
            draw.ellipse((x-23*scale,y-23*scale,x+1*scale,y+1*scale), fill=YELLOW, outline=BLACK, width=sw)
            draw.ellipse((x-10*scale,y-25*scale,x+8*scale,y-3*scale), fill=PALE_YELLOW)
        cloud()
    elif k == "fog":
        cloud()
        for yy in (y+23*scale, y+29*scale):
            draw.line((x-22*scale, yy, x+22*scale, yy), fill=BLACK, width=sw)
    else:
        cloud()
        if k == "rain":
            for dx in (-15, 0, 15):
                xx, yy = x+dx*scale, y+25*scale
                draw.line((xx,yy,xx-4*scale,yy+8*scale), fill=BLACK, width=max(2,int(3*scale)))
        if k == "storm":
            points = [(x+3*scale,y+20*scale),(x-7*scale,y+34*scale),
                      (x,y+33*scale),(x-5*scale,y+46*scale),
                      (x+10*scale,y+28*scale),(x+2*scale,y+29*scale)]
            draw.polygon(points, fill=YELLOW, outline=BLACK)
        if k == "snow":
            for dx in (-14, 0, 14):
                xx, yy = x+dx*scale, y+29*scale
                rr = 2.5*scale
                draw.ellipse((xx-rr,yy-rr,xx+rr,yy+rr), fill=BLACK)


def icon_kind(period, short):
    s = short.lower()
    if any(word in s for word in ("thunder", "t-storm")):
        return "storm"
    if any(word in s for word in ("snow", "sleet", "flurr")):
        return "snow"
    if any(word in s for word in ("rain", "shower", "drizzle")):
        return "rain"
    if any(word in s for word in ("fog", "haze", "mist", "smoke")):
        return "fog"
    if period == "night":
        if any(word in s for word in ("clear", "fair")):
            return "night"
        if any(word in s for word in ("partly", "mostly")):
            return "night-cloud"
    if "partly" in s or "mostly sunny" in s:
        return "partly"
    if any(word in s for word in ("sunny", "clear", "fair")):
        return "sunny"
    return "cloudy"


def draw_card(forecast, mode, content):
    img = Image.new("RGB", (W, H), PALE_YELLOW)
    d = ImageDraw.Draw(img)
    # Rasterize text directly to solid pixels, not antialiased gray edges.
    d.fontmode = "1"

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
        ("8 AM", "morning", 8, 136),
        ("2 PM", "noon", 136, 264),
        ("9 PM", "night", 264, 392),
    ]
    for label, key, left, right in columns:
        p = forecast[key]
        cx = (left + right) // 2

        # Period label
        lf = fit_text(d, label, right-left-12, 15, True, 11)
        lb = d.textbbox((0, 0), label, font=lf)
        d.text((cx-(lb[2]+lb[0])/2, 61), label, fill=BLACK, font=lf)

        # Weather icon centered in its own column
        weather_icon(d, cx, 105, icon_kind(key, p["short"]), 0.82)

        # Prominent centered temperature
        temp_text = f'{p["temp"]}°{p["unit"]}'
        tf = fit_text(d, temp_text, right-left-12, 25, True, 17)
        tb = d.textbbox((0, 0), temp_text, font=tf)
        d.text((cx-(tb[2]+tb[0])/2, 134), temp_text, fill=BLACK, font=tf)

        # Hourly UV index for this forecast period.
        uv = p.get("uv")
        if uv is not None:
            uv_text = f"UV {uv:g}"
            uv_font = fit_text(d, uv_text, right-left-12, 13, True, 9)
            uv_width = d.textlength(uv_text, font=uv_font)
            d.text((cx-uv_width/2, 178), uv_text, fill=BLACK, font=uv_font)

        precip = p.get("precip")
        if precip is not None:
            rain_text = f"Rain {precip}%"
            rf = fit_text(d, rain_text, right-left-12, 13, True, 9)
            rw = d.textlength(rain_text, font=rf)
            d.text((cx-rw/2, 200), rain_text, fill=BLACK, font=rf)

    # Two dividers connect the header and lower horizontal rules.
    d.line((136, 54, 136, 222), fill=BLACK, width=2)
    d.line((264, 54, 264, 222), fill=BLACK, width=2)
    d.line((8, 222, 392, 222), fill=BLACK, width=3)

    # Keep the fact visually dominant; render its source smaller and lighter.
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
    fact = content["text"]
    author = content.get("author", "")
    source_font = font(11, True) if author else None
    source_lines = wrap_part(f"— {author}", source_font, max_width) if author else []

    fact_font = font(21, True)
    fact_lines = []
    for size in range(21, 8, -1):
        candidate_font = font(size, True)
        candidate_lines = wrap_part(fact, candidate_font, max_width)
        fact_height = len(candidate_lines) * (size + 3)
        source_height = len(source_lines) * 14 + (5 if source_lines else 0)
        if fact_height + source_height <= available_bottom - available_top:
            fact_font = candidate_font
            fact_lines = candidate_lines
            break
    if not fact_lines:
        fact_font = font(9, True)
        fact_lines = wrap_part(fact, fact_font, max_width)

    fact_height = len(fact_lines) * (fact_font.size + 3)
    source_height = len(source_lines) * 14 + (5 if source_lines else 0)
    total_height = fact_height + source_height
    y = available_top + max(0, (available_bottom - available_top - total_height) // 2)

    for line in fact_lines:
        line_width = d.textlength(line, font=fact_font)
        d.text(((W-line_width)/2, y), line, fill=BLACK, font=fact_font)
        y += fact_font.size + 3

    if source_lines:
        y += 5
        for line in source_lines:
            line_width = d.textlength(line, font=source_font)
            d.text(((W-line_width)/2, y), line, fill=BLACK, font=source_font)
            y += 14

    # Simulate a pale yellow background using a sparse ordered pattern of
    # the device's actual yellow and white inks. Keep all foreground text and
    # linework snapped to solid palette colors so glyph edges stay crisp.
    palette = (BLACK, WHITE, YELLOW, RED)
    bayer4 = (
        (0, 8, 2, 10),
        (12, 4, 14, 6),
        (3, 11, 1, 9),
        (15, 7, 13, 5),
    )
    pixels = img.load()
    for py in range(H):
        for px in range(W):
            pixel = pixels[px, py]
            if pixel == PALE_YELLOW:
                pixels[px, py] = YELLOW if bayer4[py % 4][px % 4] < 3 else WHITE
            else:
                pixels[px, py] = min(
                    palette,
                    key=lambda color: sum((pixel[channel] - color[channel]) ** 2 for channel in range(3)),
                )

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
