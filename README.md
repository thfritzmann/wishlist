# Wishlist Researcher

Wishlist Researcher is a desktop app for Windows and Linux with an optional [iPhone companion](docs/IPHONE.md). Paste or open a product-link list, compare another seller of the exact product and different similar products, review prices and delivered estimates, and export the generated Markdown.

## What it does

- Accepts pasted URLs and Markdown, plain-text, or CSV lists of links. It uses nearby labels for names and infers a name from the product page when a link has no label. A separate entry is created for every in-scope URL.
- Reads product pages with a real headless Chromium browser (Selenium), so JavaScript-rendered prices and stock are visible; plain HTTP requests are only a fallback.
- Offers public web searches without an API key, with retailer-specific price and stock extraction for Target, Walmart, Amazon, Etsy, and eBay plus structured page data for other retailers.
- Searches for the exact product at other sellers and up to ten verified alternates per product across retailers and brands. Verified exact and similar offers are combined into one list sorted by estimated delivered cost; the original listing URL and its aliases are excluded. If no alternates are verified, nothing is printed beneath the product.
- Exports the compact Joplin `wishlist v6` format: product-page titles, `$item price -> $delivered total delivered` (with estimated tax and shipping when exact amounts are unavailable, and `each` for quantities above one), a blank price after the dash when no USD price can be determined, and indented numbered `(&)` alternate rows that re-runs ignore as source products.
- Sends optional Telegram notifications, with a **Send test notification** button. The bot can only message the allow-listed chat and never reads incoming messages.
- Adds researched wishlist products to local price history, with independent daily tracking for each product URL. Alternate products are never tracked in History.
- Checks tracked prices daily without an AI model, using a per-user Windows task so checks can run while the app window is closed. History contains the tracking controls.
- Checks hourly while open and sends verified price-drop alerts promptly, showing original and new prices on separate lines with the product link. Daily summaries include price changes and shopping-site counts.
- Discovers categorized shopping sites only while open and idle, with bounded checks and foreground priority. A screened commerce page is a research lead, not a guarantee of merchant safety or delivery eligibility.
- When a new library source is discovered, automatically checks it for cheaper verified prices among tracked History products, appends the offers to the cumulative **wishlist alternatives** note, updates the original History product's best-price status, and sends a Telegram alert when notifications are configured.
- Includes a **Console** tab that continuously updates with current site-search and History activity, a timestamped event log, and a Schedule row showing when the next idle site search will run. Catalog requests are paced and back off automatically when the provider rate-limits, so site discovery and new-source checks keep making progress.
- Keeps the Research tab usable on small and remote-desktop resolutions: the tab scrolls vertically, Research settings can be collapsed, Export and Publish stay visible on the primary action row, and the window re-fits itself on-screen when the display resolution changes.
- Offers a **Dark mode** toggle in the header that restyles every tab, text editor, Console, History and the price chart, and remembers the choice between sessions.
- Publishes each completed wishlist to Joplin automatically when Joplin is configured, then sends a Telegram completion alert that includes the Joplin note result. Both the wishlist note and the cumulative wishlist alternatives note use the same linked product-table layout.
- Shows real research and History progress, including unavailable attempts, without inventing progress percentages during model waits.
- Keeps the existing item-price, tax, shipping, delivered-total and section-total format. Each source product can have up to ten similar offers; pack prices are compared as quoted, without inventing per-unit prices.
- Keeps sections in the order supplied and sorts products within each section from the lowest delivered total to the highest (unpriced products last). The same ordering applies to the published Joplin wishlist table, including tables imported from an earlier note.
- Collects and validates similar offers in the app even when a local model does not call research tools. If fewer than ten offers can be verified, the output explains the shortfall.
- Publishes the current Markdown to Joplin Desktop with versioned note titles and no tags.
- Supports local OpenAI-compatible models, including LM Studio, with model discovery and local tool calling.
- Optionally uses OpenAI web search or NVIDIA Nemotron with app-provided web-search, Bing Shopping, product-page, and similar-product discovery and page tools for automated research and complete Markdown drafting.
- Uses fixed research instructions, with Research, Joplin, History, Console and iPhone tabs. The optional phone connection is off until explicitly started.
- Pre-fetches each original product page before automated drafting, so verified prices and stock are written even when the model's draft is incomplete.
- Keeps input Markdown separate from the generated result.
- Preserves source URLs, notes, quantities and excluded sections. An unavailable source can still describe the category to search, but cannot be offered as a verified purchase.
- Exports updated Markdown after review.
- Checks the configured GitHub repository for a newer release, verifies the release asset's SHA-256 digest, and installs the Windows or Linux binary.
- Ships an app icon (magnifying glass with a heart), a branded header with logo and accent bar, an installer icon, and an iOS app icon for the iPhone companion.

## Requirements

No API key is required for **Public web search** mode. It searches DuckDuckGo's non-JavaScript results, falls back to Bing when DuckDuckGo rate-limits a run, compares merchant offers from Bing Shopping, and reads structured product data from the original product pages. Target, Walmart, and Amazon have dedicated price/stock readers; other retailers are read through JSON-LD and Open Graph data from the rendered page, with a read-only Jina Reader fallback for pages that still block automated browsing. The app verifies product pages before presenting purchasable similar offers. Search leads without verified prices and stock are excluded. Delivery totals include estimated tax and shipping; confirm retailer checkout and any explicitly requested certification before buying. Public search can be throttled, and some retailers (notably Etsy and eBay) block automated page requests.

For automated research and complete Markdown drafting, select **Automated research (OpenAI API)** and enter an OpenAI API key or set `OPENAI_API_KEY` before launching. The key is kept only in memory for that run and is not written to settings. API requests and model usage are billed to the API account separately from ChatGPT subscriptions. The app itself is free and open source.

To use NVIDIA, first select **Automated research (NVIDIA Nemotron)**, then enter an NVIDIA API key or set `NVIDIA_API_KEY` before launching. The default model is `nvidia/nemotron-3.5-super-vl-120b-a12b`. Use **Test NVIDIA key** to check that the selected model accepts the key and responds. Nemotron can call the app's DuckDuckGo/Bing web-search, Bing Shopping, public product-page inspection, and similar-product discovery and page tools while it researches, then draft the Markdown. NVIDIA endpoint availability, quotas, and trial terms depend on your NVIDIA account; NVIDIA states trial prompts and responses may be recorded. API keys are used only in memory for a run and are never saved in app settings. The model field can be changed to another NVIDIA-hosted model that supports tool calling.

**Public web search (no API key)** does not call an AI model. Its method description and completion status say this explicitly. Select OpenAI or NVIDIA Nemotron to use an AI model; the **Test connection** button checks the currently selected provider.

The app starts with ZIP code `60646`, a 10.5% estimated tax rate, and Chicago, Illinois as the search area. Change these in the Research tab for the delivery location. Tax and undisclosed shipping are estimates; review retailer checkout before buying.

## Install on Windows

Download `WishlistResearcher-setup.exe` from the latest release. The installer is per-user, does not require administrator rights, and installs to `%LOCALAPPDATA%\Programs\WishlistResearcher`. It installs an on-dir build rather than a one-file executable, which avoids the `python312.dll` temporary-extraction failure. It also creates Start Menu and optional desktop shortcuts and an uninstall entry.

If you saw the `Failed to load Python DLL ... _MEI...python312.dll` error, install the current setup file. Windows self-updates use the installer to replace the installed folder build.

If a self-update fails, use **Get installer** in the app footer to open the latest release page. Update logs are written to `%APPDATA%\WishlistResearcher\update.log`.

## Local models (LM Studio)

The **Local / OpenAI-compatible** research method uses a local server's `/v1/models` and `/v1/chat/completions` endpoints. No cloud API key is required; the local API key field is optional.

1. Load your model in LM Studio and set its loaded context to match the app's configured context budget.
2. Open the **Developer** tab and start the local server on the port you intend to use.
3. In Wishlist Researcher, select **Local / OpenAI-compatible**.
4. Set the base URL to the server's exact address. The app default and tested profile use `http://localhost:1235/v1`; use `http://localhost:1234/v1` if your server is listening on 1234. The app contacts the configured endpoint and does not silently switch ports.
5. Use **List local models**, choose the loaded model, then **Test local model**.

If the app reports a refused connection, start the local server and check that its address and port match the app. Product-page retrieval needs an installed Chrome or Edge browser for the rendered-page path; the installer includes the Python browser dependencies, but does not install a browser. Plain HTTP fallback cannot read every JavaScript-rendered or blocked retailer page.

Local research uses batches of up to three products, retaining completed batches when another batch fails. The app fetches original-page evidence before drafting and collects and validates similar-product offers afterward. Models with tool support can also use the app's research tools. With model tools disabled, the model drafts from supplied evidence while the app still performs its research and validation stages. Unresolved products remain explicitly marked for review.

### Tested Mellum profile

A controlled eight-link live check completed with model ID `mellum2.1-12b-a2.5b-thinking-mtp-i1`, endpoint `http://localhost:1235/v1`, a 32,768-token loaded context, an 8,192-token output budget, model tools disabled, and a 300-second request timeout. This is a tested configuration, not a guarantee that the same context fits every computer or that every retailer can be read.

Set these environment variables before starting the app from the same PowerShell session, and load the model with a matching context in LM Studio:

```powershell
$env:WISHLIST_LOCAL_CONTEXT_TOKENS = "32768"
$env:WISHLIST_LOCAL_OUTPUT_TOKENS = "8192"
$env:WISHLIST_LOCAL_TOOLS_ENABLED = "false"
$env:WISHLIST_LOCAL_TIMEOUT_SECONDS = "300"
& "$env:LOCALAPPDATA\Programs\WishlistResearcher\WishlistResearcher.exe"
```

These values can also be stored as `local_context_tokens`, `local_output_tokens`, `local_tools_enabled`, and `local_timeout_seconds` in the app's local settings. Environment variables take precedence. Keep the app's context setting aligned with the model server; increasing only the app's budget does not increase the loaded model context. The request timeout applies per model request; a multi-batch research run can take longer.

## Publish to Joplin

Wishlist Researcher can publish the current Markdown output to Joplin Desktop through Joplin's local Data API.

1. In Joplin Desktop, enable the Web Clipper service under **Tools → Options → Web Clipper** and copy its authorization token.
2. In Wishlist Researcher, open the **Joplin** tab.
3. Enter the Joplin URL (default `http://127.0.0.1:41184`), the API token, and the target notebook (`02 notes` by default).
4. Use **Test Joplin connection**, then **Publish to Joplin** from the Joplin tab or the Research actions row.
5. The Joplin tab also shows a tree of all notebooks and notes. Expand a notebook, select a note to preview its Markdown, and use **Import selected note** to load it into the research input. Double-clicking a note also imports it. Select a notebook and use **Use selected notebook** to change the publish destination. **Refresh Joplin tree** reloads the tree after changes in Joplin.

Each publish creates a new note named after the imported Markdown file with a version number, such as `wishlist v1`, `wishlist v2`, and so on. If a title collision occurs, a timestamp is appended instead of overwriting. No tags are added. The URL, token, notebook, and version counters are stored only in the local app settings.

Published notes use the same layout as the **wishlist alternatives** note: one Markdown table per section with one product per row and **Name | Image | Price** columns. Only the product name links to the product page; the image and price cells stay plain so re-scanning a published note finds exactly one product link per row and never adds duplicate products. A product without an image shows `No image`, and an unpriced product shows `—`. The wishlist note contains only wishlist products; the `(&)` alternate rows are published to the cumulative **wishlist alternatives** note instead. That note keeps previous entries across runs, appends new alternates (similar alternates and better-price offers found at newly discovered library sources), and never adds duplicates. An existing `wishlist alternates` note in the same notebook is reused and converted to the table layout on the next sync.

This path publishes to Joplin Desktop, which then syncs to your configured Joplin Server or Cloud account. It does not call a headless Joplin Server API directly.

## Telegram notifications

1. Create a bot with **@BotFather** and copy its token.
2. Send your new bot any message once so it is allowed to reply to you.
3. In Wishlist Researcher, paste the token and your numeric chat ID into the Telegram controls in History.
4. Press **Send test notification**. The message should arrive within a few seconds.

Only allow-listed chat IDs are permitted (`9250414461` by default; extend with the `WISHLIST_TELEGRAM_CHAT_ALLOWLIST` environment variable). The app never polls for incoming messages, so the bot cannot be used to talk to anyone else. The token is stored in Windows Credential Manager through `keyring`.

## History and daily tracking

The **History** tab stores observations in `%APPDATA%/WishlistResearcher/history.db` and shows each tracked product independently, including products whose first price could not be verified. Search by product name, section or URL, select a product to view its delivered-price history, or remove selected products from tracking.

Daily checking defaults to **07:00 local time**. Use the controls in History to change the time, enable or pause checking, or check now. On Windows the app registers one per-user daily tracking task using the installed executable; Windows must be running and the user account available. The app also checks for a missed daily run when it opens. Other platforms can check while the app is open and use the displayed scheduling guidance for unattended checks.

Checks revisit the stored product pages directly; they do not start Mellum or another AI research run. Only a current, available, merchant-verified USD price can update the comparison baseline. An unavailable, blocked or ambiguous page gets a status explanation and retains its last verified price. Tax and shipping remain estimates; changes to those estimates can change the delivered total.

When Telegram price-change notifications are enabled and the bot is configured, price-change alerts report verified increases and decreases. Unchanged products do not generate price-change alerts. Configure the token and allowed chat in History; saved notification preferences still apply.

When idle site discovery adds a new shopping source, the app automatically searches that source for your tracked History products. Only merchant-verified, available USD offers that match the product and beat its current best delivered total are recorded: a cheaper offer is appended to the cumulative **wishlist alternatives** note (never added to History as a separate row), the original History row shows the best price found, and a Telegram alert is sent if notifications are configured. Checks run in small batches on later idle passes, so a large History list completes over time without slowing foreground work. The **Console** tab shows current site-search and History activity plus a timestamped log of site searches, new-source checks, History updates and Telegram alerts.

- History tracks wishlist products only. Alternate products and new-source offers are kept in the `wishlist alternatives` note, not in History, and existing non-original History rows are removed automatically once on upgrade.
- Removed products stay removed until a new research run explicitly adds them again.
- Observations older than 730 days are pruned automatically. `WISHLIST_HISTORY_DB` can select an isolated database for testing.
- Pipeline and Schedule tabs have been removed. Existing custom Windows research tasks are retained; manage those older tasks in Windows Task Scheduler if needed.

Headless research remains available for existing scripts:

```powershell
WishlistResearcher.exe --headless --input wishlist.md --provider local --joplin --notify
```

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

Build on the target operating system; PyInstaller does not cross-compile Windows and Linux binaries. For the Windows installer, create the folder build expected by Inno Setup:

```powershell
python -m pip install -r requirements-build.txt
pyinstaller --noconfirm --clean --onedir --windowed --name WishlistResearcher --icon "assets\wishlist.ico" --add-data "VERSION;." --add-data "research_pipeline.md;." --add-data "online_marketplace_library.md;." --add-data "assets;assets" --collect-all selenium --hidden-import headless --hidden-import price_tracking --hidden-import build_verification --hidden-import readiness_diagnostics wishlist_app.py
$env:APP_VERSION = (Get-Content VERSION -Raw).Trim()
iscc installer\wishlist_researcher.iss
```

Install Inno Setup before running `iscc`. Its input is the complete `dist\WishlistResearcher` folder; keep the executable and its `_internal` dependencies together. The resulting installer is `dist\WishlistResearcher-setup.exe`. A one-file portable build is a separate artifact and cannot replace this installer input folder.

For a separate Windows portable executable, use `--onefile --name WishlistResearcherPortable` instead of `--onedir --name WishlistResearcher`. For Linux, use a separate build with `--onefile`, omit `--windowed`, drop `--icon`, and change every `--add-data` separator from `;` to `:`. Chrome or Edge must be installed on the machine that runs rendered product-page research.

The app artwork lives in `assets/` (window icon, header logo and the iOS `AppIcon`); regenerate it with `python assets/make_icons.py`, which needs Pillow.

## GitHub releases and updates

Push a version tag such as `v2.2.0`, or run the `Build and publish desktop releases` workflow manually with a version input. The release workflow builds the Windows x64 portable executable, the per-user Windows installer, and the Linux x64 binary, creates a SHA-256 manifest, and publishes a GitHub release. In the app's Research tab, enter the repository as `owner/name`, choose **Check for updates**, then **Install update**. The install button appears only when a newer release for the current operating system is available. Keep the app in a folder writable by your account to install updates.

The update checker reads public GitHub Releases. A GitHub repository must be created and the source pushed before release checking can work. On Windows, updates download and run the per-user installer, which replaces the installed on-dir app and relaunches it. The portable one-file executable remains available as a separate asset for manual use. Updates are logged to `%APPDATA%\WishlistResearcher\update.log`.

The app starts its update helper with `CREATE_NO_WINDOW` only (no `DETACHED_PROCESS`) and closes only after the helper has logged that it is running. If the helper cannot start, the app stays open and shows the error with the log path; use **Get installer** to download the latest installer by hand. Builds from before this fix cannot complete an in-app update: install the latest `WishlistResearcher-setup.exe` once manually, after which in-app updates work.

## Version history and pipeline snapshots

See [CHANGELOG.md](CHANGELOG.md) for the active release history and the pipeline used by each version. Full pipeline snapshots live in [docs/pipelines](docs/pipelines).

For recommendations on adding licensed retailer/shopping APIs, exact-product matching, EWG data, and code-signing, see [RECOMMENDATIONS.md](RECOMMENDATIONS.md).

## Research review

Web search and model results can be incomplete or stale. Automated modes pre-fetch original product pages, rewrite their price/stock lines from that evidence, keep only cheaper verified options, and add each section's delivered-total sum to its heading. Alternatives still depend on live search and should be checked; if no cheaper verified listing exists for a product, the app omits that bullet rather than inventing one. No-key mode exports research notes, not a completed wishlist; edit and verify the listings before marking the output as final Markdown. The output checks catch common formatting and link problems but cannot prove a product's live stock, exact price, EWG status, or compatibility. Review product pages and checkout totals before purchase.

## License

MIT. See [LICENSE](LICENSE).


### Option results and uncertainty

Each researched product retains an indented result for another seller of the same product and for a suitable alternative. Verified cheaper offers are preferred; verified non-cheaper offers are retained and labeled. When a category cannot be verified, its bullet explains why. A completed comparison can say no cheaper version was found in the checked sources; missing original prices, blocked pages and budget limits remain explicitly incomplete. This is a bounded search, not a guarantee that every available seller has been checked. Personal-care alternatives still require official EWG verification. Shipping and delivered amounts remain labeled estimates.
