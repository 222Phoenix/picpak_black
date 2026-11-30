# PicPak Weather + Google Photos

This repository maintains two independent 400×300 images for the stock PicPak Black firmware:

- A daily Alameda, California weather/date/fact card.
- A photo selected from the public Google Photos shared album configured in `photos.py`.

Both workflows publish uniquely named images to the repository and send them to the PicPak My Agent channel through the PicPak Open API. The existing weather-card generator and design remain separate from the photo generator.

## Display rotation

The PicPak currently advances its My Agent queue once every 24 hours. To prevent two daily uploads from accumulating in the queue, the workflows alternate by Pacific calendar date:

- **Even-numbered dates:** the existing weather/date/fact card is sent.
- **Odd-numbered dates:** one Google Photos album image is selected and sent.

The image is queued ahead of the next device refresh. The frame must remain on the My Agent / Custom channel for queued content to display. This uses the stock PicPak firmware; no firmware flashing or Tesserae service is required.

## Google Photos image

`photos.py` reads the public shared album, selects a photo deterministically for the Pacific date, fits it to a 400×300 canvas, and saves it under `docs/photos/`. The PicPak performs its own four-color dithering when the image is queued.

## Required GitHub secret

Both workflows use the same repository Actions secret:

- `PICPAK_API_KEY` — the PicPak Open API bearer key.

Set it under **GitHub repository → Settings → Secrets and variables → Actions**. Do not put the key in source files or commit it.

## Schedules

- Weather workflow: several attempts around Pacific midnight; the first successful run creates that date's card, later runs reuse it.
- Google Photos workflow: one attempt around 12:17 AM Pacific every day; it uploads only on odd-numbered dates.

GitHub scheduled workflows can be delayed. If a run fails, it can be started again from the Actions tab. The idempotency keys prevent duplicate queue entries for the same image/date.

## GitHub Pages

The weather workflow continues to deploy the `docs/` directory to GitHub Pages. The PicPak upload uses unique `raw.githubusercontent.com` image URLs so it does not depend on Pages deployment timing.

## Local weather-card test

```bash
pip install Pillow
python generate.py
```
