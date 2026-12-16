#!/usr/bin/env python3
"""Generate a 400x300 daily weather-summary PicPak card for Alameda, CA."""

import json
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw

from generate import (
    W, H, BLACK, PALE_YELLOW, ROOT, font, fit_text, weather_icon,
    choose_fresh_fact,
)

OUT = ROOT / "docs" / "summary.png"
LAT, LON = 37.7652, -122.2416
TZ = "America/Los_Angeles"
USER_AGENT = "picpak-weather-summary/1.0"


def get_json(url):
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urlopen(req, timeout=30) as response:
        return json.load(response)


def weather_summary():
    from urllib.parse import urlencode

    today = datetime.now(ZoneInfo(TZ)).date().isoformat()
    params = {
        "latitude": LAT,
        "longitude": LON,
        "timezone": TZ,
        "temperature_unit": "fahrenheit",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,uv_index_max",
        "hourly": "relative_humidity_2m",
        "forecast_days": 2,
    }
    data = get_json("https://api.open-meteo.com/v1/forecast?" + urlencode(params))
    daily = data["daily"]
    try:
        index = daily["time"].index(today)
    except ValueError as exc:
        raise RuntimeError(f"Open-Meteo did not return today's forecast ({today})") from exc

    humidity_values = [
        value for stamp, value in zip(data["hourly"]["time"], data["hourly"]["relative_humidity_2m"])
        if stamp.startswith(today) and value is not None
    ]
    if not humidity_values:
        raise RuntimeError("No hourly humidity values returned for today")

    code = int(daily["weather_code"][index])
    descriptions = {
        0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
        45: "Fog", 48: "Rime fog", 51: "Light drizzle", 53: "Drizzle",
        55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Heavy freezing drizzle",
        61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain",
        67: "Heavy freezing rain", 71: "Light snow", 73: "Snow", 75: "Heavy snow",
        77: "Snow grains", 80: "Light rain showers", 81: "Rain showers",
        82: "Heavy rain showers", 85: "Snow showers", 86: "Heavy snow showers",
        95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with heavy hail",
    }
    return {
        "high": round(daily["temperature_2m_max"][index]),
        "low": round(daily["temperature_2m_min"][index]),
        "uv": round(daily["uv_index_max"][index], 1),
        "humidity": round(sum(humidity_values) / len(humidity_values)),
        "description": descriptions.get(code, "Variable conditions"),
        "code": code,
    }


def draw_condition_icon(draw, x, y, weather):
    desc = weather["description"].lower()
    if weather["code"] == 0:
        kind = "sunny"
    elif weather["code"] in (1, 2):
        kind = "partly cloudy"
    else:
        kind = "cloudy"
    weather_icon(draw, x, y, kind, 1.0)
    if any(word in desc for word in ("rain", "drizzle", "shower")):
        for dx in (-13, 0, 13):
            draw.line((x + dx, y + 22, x + dx - 3, y + 29), fill=BLACK, width=2)
    elif "snow" in desc:
        for dx in (-13, 0, 13):
            draw.line((x + dx - 3, y + 25, x + dx + 3, y + 31), fill=BLACK, width=2)
            draw.line((x + dx + 3, y + 25, x + dx - 3, y + 31), fill=BLACK, width=2)


def wrap_text(draw, text, face, max_width):
    words = str(text).split()
    lines, line = [], ""
    for word in words:
        trial = (line + " " + word).strip()
        if draw.textlength(trial, font=face) <= max_width:
            line = trial
        else:
            if line:
                lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def draw_card(weather, fact):
    img = Image.new("RGB", (W, H), PALE_YELLOW)
    d = ImageDraw.Draw(img)
    now = datetime.now(ZoneInfo(TZ))
    date_text = now.strftime("%A  %m/%d/%y")
    f = fit_text(d, date_text, 370, 31, True, 22)
    box = d.textbbox((0, 0), date_text, font=f)
    d.text(((W - (box[2] - box[0])) / 2, 8), date_text, fill=BLACK, font=f)

    # Keep the existing card's horizontal rules and their positions.
    d.line((8, 54, 392, 54), fill=BLACK, width=3)

    # One icon for the day, followed by the full-day condition.
    draw_condition_icon(d, 200, 82, weather)
    desc_font = fit_text(d, weather["description"], 360, 17, True, 12)
    desc_width = d.textlength(weather["description"], font=desc_font)
    d.text(((W - desc_width) / 2, 119), weather["description"],
           fill=BLACK, font=desc_font)

    # Three evenly spaced metric groups; no vertical separators.
    metrics = [
        ("HIGH", f'{weather["high"]}°'),
        ("LOW", f'{weather["low"]}°'),
        ("UV", f'{weather["uv"]:g}'),
        ("HUMIDITY", f'{weather["humidity"]}%'),
    ]
    centers = (55, 151, 249, 345)
    for (label, value), cx in zip(metrics, centers):
        lf = fit_text(d, label, 88, 11, True, 9)
        vf = fit_text(d, value, 88, 23, True, 16)
        lw = d.textlength(label, font=lf)
        vw = d.textlength(value, font=vf)
        d.text((cx - lw / 2, 158), label, fill=BLACK, font=lf)
        d.text((cx - vw / 2, 176), value, fill=BLACK, font=vf)

    d.line((8, 222, 392, 222), fill=BLACK, width=3)

    # Preserve the daily-fact footer's content, typography, and wrapping logic.
    parts = [fact["text"]]
    if fact.get("author"):
        parts.append(f'— {fact["author"]}')

    def wrap_part(text, face, max_width):
        return wrap_text(d, str(text).replace("\\n", " "), face, max_width)

    top, bottom, max_width = 228, 297, 372
    lines, body_font = [], font(22, True)
    for size in range(22, 9, -1):
        candidate_font = font(size, True)
        candidate_lines = []
        for part in parts:
            candidate_lines.extend(wrap_part(part, candidate_font, max_width))
        if len(candidate_lines) * (size + 3) <= bottom - top:
            body_font, lines = candidate_font, candidate_lines
            break
    if not lines:
        body_font = font(10, True)
        for part in parts:
            lines.extend(wrap_part(part, body_font, max_width))

    line_height = body_font.size + 3
    y = top + max(0, (bottom - top - len(lines) * line_height) // 2)
    for line in lines:
        width = d.textlength(line, font=body_font)
        d.text(((W - width) / 2, y), line, fill=BLACK, font=body_font)
        y += line_height
    return img


def main():
    weather = weather_summary()
    _, fact = choose_fresh_fact()
    image = draw_card(weather, fact)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    image.save(OUT, "PNG", optimize=True)
    print(f"Wrote {OUT}: {weather}; fact={fact.get('text', '')}")


if __name__ == "__main__":
    main()
