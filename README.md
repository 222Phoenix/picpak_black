# PicPak Daily Weather Card

This repository generates and publishes one 400×300 daily weather/date/fact card for Alameda, California, then pushes it to a stock PicPak using the PicPak Open API.

## Daily workflow

The weather workflow is `.github/workflows/daily.yml`.

- Checks every 15 minutes (UTC cron: minutes 5, 20, 35, and 50) until today's Pacific-time card has been successfully deployed.
- Can also be started manually from the GitHub Actions tab.
- Fetches the National Weather Service hourly forecast.
- Generates the daily card with a fresh daily fact.
- Publishes the card to GitHub Pages and pushes it to the PicPak.
- Records the date only after the PicPak API accepts the card.

GitHub scheduled workflows can be delayed. The watchdog workflow checks for a missed or incomplete daily deployment and can dispatch the weather workflow again.

## Required GitHub Actions secret

The weather workflow uses this repository Actions secret:

- `PICPAK_API_KEY` — the PicPak Open API bearer key.

Set it under **GitHub repository → Settings → Secrets and variables → Actions**. Keep the key out of source files and commits.

## Card URLs

- Latest card: [docs/daily.png](https://222phoenix.github.io/picpak_black/daily.png)
- Latest image metadata: [docs/latest.json](https://222phoenix.github.io/picpak_black/latest.json)

## Local weather-card test

```bash
pip install Pillow
python generate.py
```
