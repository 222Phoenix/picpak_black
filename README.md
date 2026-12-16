# PicPak Daily Weather Card

This repository generates a 400×300 four-color daily weather card for Alameda, California, publishes it through GitHub Pages, and sends it to a stock PicPak using the PicPak Open API.

The repository contains the weather-card pipeline only; Google Photos integration has been removed.

## Daily weather workflow

The main workflow is `.github/workflows/daily.yml`.

- Checks every 15 minutes (UTC cron minutes 5, 20, 35, and 50) until today's card has been successfully published and accepted by PicPak.
- Can also be started manually from the GitHub Actions tab or dispatched by the watchdog.
- Gets the National Weather Service hourly forecast and selects the forecast periods closest to 8 AM, noon, and 9 PM Alameda time.
- Generates the card with the date, three forecast periods, and a daily fact.
- Rotates among five configured fact sources and avoids reusing recent facts. The selected fact is saved so retries on the same Pacific-time date reuse it.
- Publishes the card to GitHub Pages and submits it to the PicPak API.
- Records the deployment date only after PicPak accepts the card.

GitHub scheduled workflows can be delayed. The separate `.github/workflows/weather-watchdog.yml` checks twice an hour (UTC minutes 13 and 43) for a missing or incomplete daily publication. If needed, it dispatches the main weather workflow unless one is already active.

## Weather-card image retention

The daily workflow retains **30 calendar days** of versioned weather-card images named `docs/weather-YYYY-MM-DD-*.png`. During a successful generation run, it deletes versioned cards dated earlier than the 30-day window and commits those deletions to the repository.

The rolling files `docs/daily.png` and `docs/weather.png`, plus `docs/latest.json`, are kept as current pointers and are not removed by this cleanup.

## GitHub Pages URLs

- Current card: [daily.png](https://222phoenix.github.io/picpak_black/daily.png)
- Latest version metadata: [latest.json](https://222phoenix.github.io/picpak_black/latest.json)

## Required GitHub Actions secret

The main weather workflow requires this repository Actions secret:

- `PICPAK_API_KEY` — PicPak Open API bearer key.

Configure it under **GitHub repository → Settings → Secrets and variables → Actions**. Do not put the key in source files or commits.

## Other workflows

- `.github/workflows/pages.yml` deploys the `docs/` directory to GitHub Pages when its contents change, and can also be run manually.
- `.github/workflows/weather-watchdog.yml` monitors whether today's weather card was published successfully.

## Run the generator locally

Requires Python 3 and Pillow. The generator fetches live NWS forecast data and daily-fact source content over the internet.

```bash
pip install Pillow
python generate.py
```

The generated image is written to `docs/weather.png`. Daily fact state is stored in `daily_fact.json` and `fact_history.json`.

## Daily weather summary variant

The separate `.github/workflows/daily-summary.yml` workflow generates a second card layout with the same weekday/date header, horizontal rules, and daily-fact footer as the original card. Its middle section has one icon for the day, the daily weather description, high and low temperatures, maximum UV index, and mean daytime relative humidity. It has no vertical dividers.

Run **Daily PicPak Weather Summary** manually from GitHub Actions to generate `docs/summary.png` and an artifact preview. This is deliberately separate from the original daily workflow and does not automatically replace the card on the PicPak.

