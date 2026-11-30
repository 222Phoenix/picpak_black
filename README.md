# PicPak Weather + Google Photos

This repository maintains two independent 400×300 images for the stock PicPak Black firmware:

- A daily Alameda, California weather/date/fact card.
- A photo selected from the public Google Photos shared album configured in `photos.py`.

## Temporary Google Photos-only test mode

**The weather workflow is paused.** Its automatic schedule and push trigger have been removed, and its PicPak upload step has been removed. The weather generator and existing card files are preserved; the weather workflow can still be run manually to regenerate the website card, but it will not send anything to the PicPak.

**Google Photos is the only automatic PicPak image during this test.** Its workflow runs daily around 12:17 AM Pacific and can also be run manually. It selects a photo from the public shared album, prepares a 400×300 image, publishes a unique image URL, and sends that image to the PicPak My Agent queue.

The PicPak must remain on the My Agent / Custom channel for pushed content to display. This uses the stock firmware; no firmware flashing or Tesserae service is required.

## Google Photos image

`photos.py` reads the public shared album, selects a photo deterministically for the Pacific date, fits it to a 400×300 canvas, and saves it under `docs/photos/`. The PicPak applies its four-color dithering when the image is queued.

## Required GitHub secret

The Google Photos workflow uses this repository Actions secret:

- `PICPAK_API_KEY` — the PicPak Open API bearer key.

Set it under **GitHub repository → Settings → Secrets and variables → Actions**. Do not put the key in source files or commit it.

## Schedules

- **Google Photos:** daily around 12:17 AM Pacific.
- **Weather:** paused during this test. To restore the weather card, restore its scheduled trigger and PicPak upload step, then decide whether to alternate it with Google Photos or use a different display schedule.

GitHub scheduled workflows can be delayed. Failed runs can be started again from the Actions tab. An idempotency key prevents duplicate uploads for the same photo/date.

## GitHub Pages

The weather workflow retains its GitHub Pages deployment steps for manual use. Google Photos images are sent using unique `raw.githubusercontent.com` URLs, so the PicPak upload does not depend on Pages deployment timing.

## Local weather-card test

```bash
pip install Pillow
python generate.py
```
