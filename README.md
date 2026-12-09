# Wishlist Researcher

Wishlist Researcher is a small desktop app for Windows and Linux. Paste or open a product-link list, apply an editable research pipeline, review the generated Markdown, and export it as a new file.

## What it does

- Accepts pasted URLs and Markdown, plain-text, or CSV lists of links. It uses nearby labels for names and infers a name from the product page when a link has no label. A separate entry is created for every in-scope URL.
- Reads product pages with a real headless Chromium browser (Selenium), so JavaScript-rendered prices and stock are visible; plain HTTP requests are only a fallback.
- Offers public web searches without an API key, with retailer-specific price and stock extraction for Target, Walmart, and Amazon plus structured page data for other retailers.
- Routes cheaper-option searches through the bundled [online marketplace library](online_marketplace_library.md) (540 curated marketplaces, resale services and comparison sites) and matches products by GTIN/UPC/MPN when the page exposes it.
- Sends optional Telegram notifications, with a **Send test notification** button. The bot can only message the allow-listed chat and never reads incoming messages.
- Records every run in a local price history and charts each product's delivered total over time.
- Runs the whole pipeline headless on a Windows Task Scheduler entry (daily, weekly, hourly or once), with Joplin publishing and a Telegram summary.
- Adds a delivered-total sum to each section heading and, for each product, up to two verified cheaper options: an exact same product (used or refurbished allowed) and a different alternative product, both with tax and shipping calculated.
- Sorts products within each section from the cheapest verified delivered total to the most expensive.
- Automatically fills missing cheaper options even when the model does not call the research tool.
- Publishes the current Markdown to Joplin Desktop with versioned note titles and no tags.
- Supports local OpenAI-compatible models, including LM Studio, with model discovery and local tool calling.
- Optionally uses OpenAI web search or NVIDIA Nemotron with app-provided web-search, Bing Shopping, product-page, and cheaper-option tools for automated research and complete Markdown drafting.
- Starts with the wishlist pipeline in the app and lets you edit and save it locally.
- Pre-fetches each original product page before automated drafting, so verified prices and stock are written even when the model's draft is incomplete.
- Keeps input Markdown separate from the generated result.
- Checks that every supplied product URL remains on a top-level product entry and flags search-result links or empty “no alternative” bullets.
- Exports updated Markdown after review.
- Checks the configured GitHub repository for a newer release, verifies the release asset's SHA-256 digest, and installs the Windows or Linux binary.

## Requirements

No API key is required for **Public web search** mode. It searches DuckDuckGo's non-JavaScript results, falls back to Bing when DuckDuckGo rate-limits a run, compares merchant offers from Bing Shopping, and reads structured product data from the original product pages. Target, Walmart, and Amazon have dedicated price/stock readers; other retailers are read through JSON-LD and Open Graph data from the rendered page, with a read-only Jina Reader fallback for pages that still block automated browsing. Results are research leads, not verified offers: confirm the product match, current price, stock, shipping, tax, and any EWG Verified record at the source before using them. Public search can be throttled, and some retailers (notably Etsy and eBay) block automated page requests.

For automated research and complete Markdown drafting, select **Automated research (OpenAI API)** and enter an OpenAI API key or set `OPENAI_API_KEY` before launching. The key is kept only in memory for that run and is not written to settings. API requests and model usage are billed to the API account separately from ChatGPT subscriptions. The app itself is free and open source.

To use NVIDIA, first select **Automated research (NVIDIA Nemotron)**, then enter an NVIDIA API key or set `NVIDIA_API_KEY` before launching. The default model is `nvidia/nemotron-3.5-super-vl-120b-a12b`. Use **Test NVIDIA key** to check that the selected model accepts the key and responds. Nemotron can call the app's DuckDuckGo/Bing web-search, Bing Shopping, public product-page inspection, and cheaper-option tools while it researches, then draft the Markdown. NVIDIA endpoint availability, quotas, and trial terms depend on your NVIDIA account; NVIDIA states trial prompts and responses may be recorded. API keys are used only in memory for a run and are never saved in app settings. The model field can be changed to another NVIDIA-hosted model that supports tool calling.

**Public web search (no API key)** does not call an AI model. Its method description and completion status say this explicitly. Select OpenAI or NVIDIA Nemotron to use an AI model; the **Test connection** button checks the currently selected provider.

The app starts with ZIP code `60646`, a 10.5% estimated tax rate, and Chicago, Illinois as the search area. Change these in the Research tab for the delivery location. Tax and undisclosed shipping are estimates; review retailer checkout before buying.

## Install on Windows

Download `WishlistResearcher-setup.exe` from the latest release. The installer is per-user, does not require administrator rights, and installs to `%LOCALAPPDATA%\Programs\WishlistResearcher`. It installs an on-dir build rather than a one-file executable, which avoids the `python312.dll` temporary-extraction failure. It also creates Start Menu and optional desktop shortcuts and an uninstall entry.

If you saw the `Failed to load Python DLL ... _MEI...python312.dll` error, install v0.11.0 once with the setup file. After that, future Windows updates run the installer automatically.

If a self-update fails, use **Get installer** in the app footer to open the latest release page. Update logs are written to `%APPDATA%\WishlistResearcher\update.log`.

## Local models (LM Studio)

The **Local / OpenAI-compatible** research method uses a local server's `/v1/models` and `/v1/chat/completions` endpoints. No cloud API key is required; the local API key field is optional.

1. Load your model in LM Studio.
2. Open the **Developer** tab and start the local server (default port `1234`).
3. In Wishlist Researcher, select **Local / OpenAI-compatible**.
4. Leave the base URL at `http://localhost:1234/v1` or enter the host/port for another machine. If LM Studio is using a different port, **List local models** also checks 1235 and 1236 automatically.
5. Use **List local models**, choose a model, then **Test local model**.

If the app reports `No connection could be made because the target machine actively refused it`, LM Studio's local server is not running on that port. Start the server in LM Studio's Developer tab and retry.

The app uses the same tool-calling research loop as NVIDIA mode. Local research is processed one Markdown section at a time so a long wishlist does not exceed the local model's output limit. If a local model does not support tools, the app's deterministic preflight, automatic option fill, sorting, and totals still run, but the model cannot call `search_web` or `find_cheaper_options` directly.

### Recommended models for a GTX 1080 Ti (11 GB VRAM)

| Model | Quant | Approx. size | Recommendation |
| --- | --- | --- | --- |
| Mellum2.1 12B A2.5B Thinking MTP | Q4_K_S | 7.7 GB | Best overall fit. 2.5B active parameters, tool-trained, fast. Start with 16K context; try 24K–32K if it fits. |
| Gemma 4 12B Instruct | Q4_K_M | 7.6 GB | Good drafting quality. Dense 12B will be slower than Mellum. Use 8K–16K context. |
| Qwen2.5-14B-Instruct | Q4_K_M | ~9 GB | Higher-quality tool calling if it fits. Use 4K–8K context and expect slower generation. |
| Llama 3.1 8B Instruct | Q5_K_M | ~5.7 GB | Fastest fallback; weaker reasoning and tool use. |

Avoid the local **Nemotron 3.5 Super VL 120B** build on 11 GB VRAM: the installed Q4_K_M file is about 71.8 GB. For a 1080 Ti, use Q4 GGUF models, offload as many layers as possible, keep context to what fits, and expect no BF16/tensor-core acceleration.

## Publish to Joplin

Wishlist Researcher can publish the current Markdown output to Joplin Desktop through Joplin's local Data API.

1. In Joplin Desktop, enable the Web Clipper service under **Tools → Options → Web Clipper** and copy its authorization token.
2. In Wishlist Researcher, open the **Joplin** tab.
3. Enter the Joplin URL (default `http://127.0.0.1:41184`), the API token, and the target notebook (`02 notes` by default).
4. Use **Test Joplin connection**, then **Publish to Joplin** from the Joplin tab or the Research actions row.
5. The Joplin tab also shows a tree of all notebooks and notes. Expand a notebook, select a note to preview its Markdown, and use **Import selected note** to load it into the research input. Double-clicking a note also imports it. Select a notebook and use **Use selected notebook** to change the publish destination. **Refresh Joplin tree** reloads the tree after changes in Joplin.

Each publish creates a new note named after the imported Markdown file with a version number, such as `wishlist v1`, `wishlist v2`, and so on. If a title collision occurs, a timestamp is appended instead of overwriting. No tags are added. The URL, token, notebook, and version counters are stored only in the local app settings.

This path publishes to Joplin Desktop, which then syncs to your configured Joplin Server or Cloud account. It does not call a headless Joplin Server API directly.

## Telegram notifications

1. Create a bot with **@BotFather** and copy its token.
2. Send your new bot any message once so it is allowed to reply to you.
3. In Wishlist Researcher, paste the token and your numeric chat ID into the Telegram rows in Research settings.
4. Press **Send test notification**. The message should arrive within a few seconds.

Only allow-listed chat IDs are permitted (`9250414461` by default; extend with the `WISHLIST_TELEGRAM_CHAT_ALLOWLIST` environment variable). The app never polls for incoming messages, so the bot cannot be used to talk to anyone else. The token is stored in Windows Credential Manager through `keyring`.

## Price history and charts

The **History** tab keeps a local SQLite file (`%APPDATA%\WishlistResearcher\history.db`) with one observation per product and per verified option for every run. The table shows the latest delivered total, the change since the previous run, and how many runs have been recorded. Selecting a product draws its delivered-total line chart with the original, same-product and alternative series.

- Products are keyed by retailer product identity (ASIN, TCIN, Walmart item id, …), so a tracked item keeps its history when its URL gains tracking parameters or a slug.
- Observations older than 730 days are pruned automatically; **Clear history** deletes everything.
- Set `WISHLIST_HISTORY_DB` to point at a different database file (useful for testing).

## Scheduled runs

The **Schedule** tab creates a per-user Windows Task Scheduler entry that starts the app with `--headless`, so the research run happens without a window.

1. Choose the input link list and an optional output path.
2. Pick a cadence: daily, weekly (for example `MON,THU`), every N hours, or once.
3. Choose whether the run should publish to Joplin and send the Telegram summary.
4. **Create or update task**. The app writes a small `.cmd` launcher next to its settings and registers it; **Run now** tests it immediately, **Show command** displays the exact command and the cron equivalent.

Every headless run appends to `%APPDATA%\WishlistResearcher\scheduled-runs.log`. From a terminal the same mode is available directly:

```powershell
WishlistResearcher.exe --headless --input wishlist.md --provider local --joplin --notify
python wishlist_app.py --headless --input wishlist.md --check   # print the resolved config only
```

Cloud providers read their key from `OPENAI_API_KEY` / `NVIDIA_API_KEY`, or from the Windows Credential Manager entries `openai-api-key` / `nvidia-api-key` when the environment variable is not set. Local models need no key.

## Run from source

Python 3.10 or newer with Tkinter is required.

```powershell
python wishlist_app.py
```

```bash
python3 wishlist_app.py
```

Product-page access uses Selenium with an installed Chrome or Edge browser. Install the optional runtime dependencies once:

```powershell
python -m pip install selenium webdriver-manager keyring
```

If Chrome or Selenium is missing, the app falls back to plain HTTP requests automatically and the *Product page access* row in Research settings shows which engine is in use. `requirements-build.txt` lists the packages needed to package a desktop release.

Run the regression tests with:

```bash
python -m unittest discover -s tests -v
```

## Build locally

```bash
python -m pip install -r requirements-build.txt
pyinstaller --noconfirm --clean --onefile --windowed --name WishlistResearcher --add-data "VERSION;." --add-data "research_pipeline.md;." --add-data "online_marketplace_library.md;." --collect-submodules selenium --hidden-import headless wishlist_app.py
```

On Linux, use `--add-data "VERSION:."` and omit `--windowed`. Build separately on each target operating system; PyInstaller does not cross-compile Windows and Linux binaries.

To build the Windows installer after the portable executable exists, install Inno Setup and run:

```powershell
$env:APP_VERSION = "0.11.0"
iscc installer\wishlist_researcher.iss
```

The installer is written to `dist\WishlistResearcher-setup.exe`.

## GitHub releases and updates

Push a version tag such as `v0.11.0`, or run the `Build and publish desktop releases` workflow manually with a version input. The release workflow builds the Windows x64 portable executable, the per-user Windows installer, and the Linux x64 binary, creates a SHA-256 manifest, and publishes a GitHub release. In the app's Research tab, enter the repository as `owner/name`, choose **Check for updates**, then **Install update**. The install button appears only when a newer release for the current operating system is available. Keep the app in a folder writable by your account to install updates.

The update checker reads public GitHub Releases. A GitHub repository must be created and the source pushed before release checking can work. On Windows, updates now download and run the per-user installer, which replaces the installed on-dir app and relaunches it. The portable one-file executable remains available as a separate asset for manual use. Updates are logged to `%APPDATA%\WishlistResearcher\update.log`.

## Version history and pipeline snapshots

See [CHANGELOG.md](CHANGELOG.md) for the active release history and the pipeline used by each version. Full pipeline snapshots live in [docs/pipelines](docs/pipelines).

For recommendations on adding licensed retailer/shopping APIs, exact-product matching, EWG data, and code-signing, see [RECOMMENDATIONS.md](RECOMMENDATIONS.md).

## Research review

Web search and model results can be incomplete or stale. Automated modes pre-fetch original product pages, rewrite their price/stock lines from that evidence, keep only cheaper verified options, and add each section's delivered-total sum to its heading. Alternatives still depend on live search and should be checked; if no cheaper verified listing exists for a product, the app omits that bullet rather than inventing one. No-key mode exports research notes, not a completed wishlist; edit and verify the listings before marking the output as final Markdown. The output checks catch common formatting and link problems but cannot prove a product's live stock, exact price, EWG status, or compatibility. Review product pages and checkout totals before purchase.

## License

MIT. See [LICENSE](LICENSE).

