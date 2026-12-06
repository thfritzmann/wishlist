# Wishlist Researcher

Wishlist Researcher is a small desktop app for Windows and Linux. Paste or open a product-link list, apply an editable research pipeline, review the generated Markdown, and export it as a new file.

## What it does

- Accepts pasted URLs and Markdown, plain-text, or CSV lists of links. It uses nearby labels for names and infers a name from the product page when a link has no label. A separate entry is created for every in-scope URL.
- Uses live web search through the OpenAI Responses API to research linked products.
- Starts with the wishlist pipeline in the app and lets you edit and save it locally.
- Keeps input Markdown separate from the generated result.
- Checks that every supplied product URL remains on a top-level product entry and flags search-result links or empty “no alternative” bullets.
- Exports updated Markdown after review.
- Checks the configured GitHub repository for a newer release, verifies the release asset's SHA-256 digest, and installs the Windows or Linux binary.

## Requirements

Product research requires an OpenAI API key with Responses API access. Enter the key in the app or set `OPENAI_API_KEY` before launching. The key is kept only in memory for that run and is not written to settings. API requests, model usage, and web search are billed to the API account. The app itself is free and open source.

The app starts with ZIP code `60646`, a 10.5% estimated tax rate, and Chicago, Illinois as the search area. Change these in the Research tab for the delivery location. Tax and undisclosed shipping are estimates; review retailer checkout before buying.

## Run from source

Python 3.10 or newer with Tkinter is required.

```powershell
python wishlist_app.py
```

```bash
python3 wishlist_app.py
```

The runtime uses Python's standard library. `requirements-build.txt` is only needed to package a desktop release.

## Build locally

```bash
python -m pip install -r requirements-build.txt
pyinstaller --noconfirm --clean --onefile --windowed --name WishlistResearcher --add-data "VERSION;." wishlist_app.py
```

On Linux, use `--add-data "VERSION:."` and omit `--windowed`. Build separately on each target operating system; PyInstaller does not cross-compile Windows and Linux binaries.

## GitHub releases and updates

Push a version tag such as `v0.1.1`. The release workflow builds Windows x64 and Linux x64 binaries, creates a SHA-256 manifest, and publishes a GitHub release. In the app's Research tab, enter the repository as `owner/name`, choose **Check for updates**, then **Install update**. The install button appears only when a newer release for the current operating system is available. Keep the app in a folder writable by your account to install updates.

The update checker reads public GitHub Releases. A GitHub repository must be created and the source pushed before release checking can work.

## Research review

Web search and model results can be incomplete or stale. The output checks catch common formatting and link problems but cannot prove a product's live stock, exact price, EWG status, or compatibility. Review product pages and checkout totals before purchase.

## License

MIT. See [LICENSE](LICENSE).
