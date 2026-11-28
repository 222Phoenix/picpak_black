# PicPak Daily Weather Card

Generates a 400×300 PNG for a PicPak frame.

## What it does

Every day the GitHub Action:

1. Gets Alameda, California hourly weather from the National Weather Service API.
2. Creates morning/noon/night weather rows with weather information.
3. Alternates the bottom section between a general-knowledge fact and a motivational quote.
4. Fetches the selected day's content from its external source:
   - **Daily Facts** — general-knowledge facts from Today's Daily Fact.
   - **ZenQuotes** — a daily motivational quote.
5. Saves the result as `docs/weather.png`.
6. Creates a uniquely named image such as `weather-2026-11-27-123456789-1.png`.
7. Updates `docs/latest.json` with the unique image URL.
8. Commits the generated files and deploys them to GitHub Pages.

## Daily content

The bottom section alternates by Pacific calendar date:

- **Even-numbered calendar days:** Daily Facts
- **Odd-numbered calendar days:** ZenQuotes

The generator uses the source's own daily item, so rerunning the workflow on the same day keeps the same fact or quote rather than selecting a random item.

### Sources

- **Daily Facts:** https://www.todaysdailyfact.com/
- **ZenQuotes:** https://zenquotes.io/

ZenQuotes attribution is included with the quote on the generated card.

The old local quote, trivia, and joke collection has been removed from the repository. No static content pool is required.

## GitHub Pages and PicPak

In the repository settings, enable Pages using:

- Source: GitHub Actions

The stable preview image remains available at:

`https://222phoenix.github.io/picpak_black/weather.png`

**For PicPak uploads, use the unique image URL instead.** Each workflow run creates a new filename containing the Pacific date, GitHub run ID, and run attempt. This prevents PicPak or an intermediary CDN from reusing an older image cached under the same URL.

The current unique URL is also written to:

`https://222phoenix.github.io/picpak_black/latest.json`

The GitHub Actions run summary prints the exact unique URL after generation. Copy that URL when adding the image to the PicPak My Agent queue.

## Important

The workflow generates and publishes the image, but does **not** automatically push it into PicPak. The image must currently be added to the PicPak My Agent queue separately. No supported public API for sending a generated image from GitHub Actions has been documented or configured.

## Local test

```bash
pip install Pillow
python generate.py
```

The result is `docs/weather.png`.

## Time

The generator uses Pacific time for the date and daily content selection. The GitHub Actions schedule runs around Pacific midnight.
