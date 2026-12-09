# Changelog and Pipeline History

This is the active version-history document for Wishlist Researcher. It records
each released version, the user-visible changes, and the research pipeline used
by that version.

- Current version: **2.0.1**
- Current pipeline: [research_pipeline.md](research_pipeline.md)
- Pipeline snapshots: [docs/pipelines](docs/pipelines)
- Improvement recommendations: [RECOMMENDATIONS.md](RECOMMENDATIONS.md)

## Version history

### v2.0.1 — 2026-12-08

**Changes**

- Implement headless Chromium browser automation with Selenium for robust product page access, replacing fragile urllib requests.
- Integrate `online_marketplace_library.md` to route searches through approved marketplaces and apply cost normalization rules.
- Add "Test Notification" button in the UI to send Telegram test messages via the configured bot.
- Fix original-link check warnings by improving product URL validation and fallback handling.
- Update Windows installer to v2.0.1 with improved logging and recovery.
- Enhance Joplin integration with file explorer and versioned note publishing.

### v2.0.0 — 2026-12-08

**Changes**

- Update to version 2.0.0 with secrets management using Windows Credential Manager,
  price history charts, Telegram notifications, Joplin integration, and improved
  alternate product finding.
- Implement secrets management via `keyring` and `cmdkey` for storing SerpAPI key
  and other API secrets.
- Add price history storage and dynamic charts tab for each product's price over time.
- Implement Telegram bot notifications for price drops and app updates.
- Publish research results to Joplin notebook "02 notes" with versioned notes.
- Enhance product matching to support GTIN/UPC/MPN and fallback to title similarity.
- Integrate EWG public records for product safety information.
- Add support for multiple retailer APIs including Amazon PA-API, eBay Browse API,
  Walmart API, Best Buy API, Etsy API, B&H API, iHerb API, Back Market, Swappa,
  Poshmark, Mercari, Whatnet where available.
- Implement alternate product finding: for each product, find one exact same product
  from another source (used/refurbished allowed) and one cheaper alternative product.
- Sort products within each section by delivered total from least to most expensive.
- Update installer and signing process; code signing deferred.
- Cache retention set to 90 days.
- Fix local research batching and Windows installer issues from v0.11.0.

**Pipeline snapshot:** [docs/pipelines/v2.0.0.md](docs/pipelines/v2.0.0.md)

### v0.11.0 — 2026-12-08

**Changes**

- Fixes local-model output-limit failures by processing one Markdown section at
  a time and increasing the local output budget.
- Adds a compact-output instruction for local models and merges the per-section
  drafts before sorting and computing section totals.
- Switches the Windows-installed app to a PyInstaller **on-dir** build, avoiding
  the `python312.dll` load failure caused by one-file temporary extraction.
- Windows updates now run the installer instead of replacing a running one-file
  executable.
- Keeps a portable one-file Windows build as a separate release asset for
  users who prefer it.
- Adds section-splitting regression coverage.

**Pipeline snapshot:** [docs/pipelines/v0.11.0.md](docs/pipelines/v0.11.0.md)

### v0.10.1 — 2026-12-08

**Changes**

- Auto-detects LM Studio's local server on ports 1234, 1235, and 1236 when
  the configured local base URL is not reachable.
- Uses a larger test token budget and disables local reasoning for short
  connection tests, so reasoning-capable models can return a visible reply.
- Local research requests use `reasoning_effort: none` for faster drafting;
  the app's deterministic research and option passes still run.
- Restores section headings that local models omit and removes malformed
  top-level option lines and bogus option headings from model output.
- Adds regression tests for missing-heading restoration and malformed option
  cleanup.

**Pipeline snapshot:** [docs/pipelines/v0.10.1.md](docs/pipelines/v0.10.1.md)

### v0.10.0 — 2026-12-08

**Changes**

- Adds a **Local / OpenAI-compatible** research provider.
- Supports LM Studio and other servers exposing `/v1/models` and
  `/v1/chat/completions`.
- Adds a configurable local base URL (default `http://localhost:1234/v1`),
  optional local API key, and **List local models** model discovery.
- Adds a **Test local model** connection check.
- Uses the same tool-calling research loop as NVIDIA, with local-specific
  request settings and a system-role prompt for broader compatibility.
- Saves local base URL, model, and optional key in the local app settings.
- Adds local model listing and local endpoint regression tests.

**Pipeline snapshot:** [docs/pipelines/v0.10.0.md](docs/pipelines/v0.10.0.md)

### v0.9.0 — 2026-12-08

**Changes**

- Adds a Joplin notebook/note tree to the Joplin tab.
- Loads all Joplin notebooks and notes through the local Data API, with a
  refresh button and automatic loading when the tab is first opened.
- Selecting a note shows a preview of its Markdown body.
- Adds **Import selected note**, which loads the note body into the research
  input and switches to the Research tab.
- Adds **Use selected notebook**, which changes the publish target for future
  versioned notes.
- Double-clicking a note imports it; double-clicking a notebook selects it as
  the publish target.
- Highlights and opens the currently configured publish notebook in the tree.

**Pipeline snapshot:** [docs/pipelines/v0.9.0.md](docs/pipelines/v0.9.0.md)

### v0.8.0 — 2026-12-08

**Changes**

- Adds a **Joplin** tab with local Joplin Desktop Data API settings:
  URL, API token, and target notebook.
- Adds **Test Joplin connection** and **Publish to Joplin** buttons.
- Publishes to the **02 notes** notebook by default.
- Creates a new note on every publish, titled from the imported Markdown file
  with a version number: `<file name> v1`, `<file name> v2`, and so on.
- If a title collision occurs, appends a timestamp instead of overwriting.
- Saves the Joplin URL, token, notebook, and version counters only in the local
  app settings. No tags are added.
- Adds Joplin notebook lookup and versioned note-creation regression tests.

**Pipeline snapshot:** [docs/pipelines/v0.8.0.md](docs/pipelines/v0.8.0.md)

### v0.7.0 — 2026-12-07

**Changes**

- Sorts products within each section from the cheapest verified delivered total
  to the most expensive. Products without a verified total are placed last.
- Adds an automatic option-fill pass. Even if the model does not call the
  research tool, the app now searches for one cheaper exact product (used or
  refurbished allowed) and one cheaper alternative product for every item that
  has a verified original price.
- Keeps only options whose delivered total—item price plus tax plus shipping—is
  lower than the original product's delivered total.
- Adds a per-user Windows installer (`WishlistResearcher-setup.exe`) that
  installs to `%LOCALAPPDATA\Programs\WishlistResearcher` without administrator
  rights.
- Makes the Windows updater recoverable and logged:
  - waits for the old process to exit,
  - removes the Mark-of-the-Web block,
  - verifies the new process stays running,
  - restores and relaunches the previous version if the new one exits,
  - writes a log to `%APPDATA\WishlistResearcher\update.log`.
- Adds a **Get installer** button that opens the latest release page, so a
  failed self-update has a recovery path.
- Adds section-total and two-option regression tests.

**Pipeline snapshot:** [docs/pipelines/v0.7.0.md](docs/pipelines/v0.7.0.md)

### v0.6.0 — 2026-12-07

**Changes**

- Adds a delivered-total sum to each section heading.
- Adds up to two verified cheaper options per product:
  - the exact same product from another source, with used/refurbished allowed;
  - a different cheaper alternative product.
- Adds a `find_cheaper_options` NVIDIA tool with DuckDuckGo/Bing web search,
  Bing Shopping merchant offers, and retailer page inspection.
- Drops options that are not cheaper after tax and shipping.
- Improves the search layer with Bing fallbacks, relevance filtering, retailer
  cookie sessions, 429/503 retries, Target/Walmart/Amazon adapters, and a Jina
  Reader fallback.
- Adds regression tests to the release workflow.

**Pipeline snapshot:** [docs/pipelines/v0.6.0.md](docs/pipelines/v0.6.0.md)

### v0.5.0 — unreleased development line

This version was folded into v0.6.0 and was not published as a separate release.
It introduced the verified original-page preflight, retailer-specific price
extraction, deterministic original-line repair, and removal of model prefaces
and "not verified" placeholder bullets.

**Pipeline snapshot:** same rules as [docs/pipelines/v0.4.0.md](docs/pipelines/v0.4.0.md)

### v0.4.0 — 2026-12-06

**Changes**

- Adds a provider-specific API connection test.
- Makes it explicit that public web search mode does not call an AI model.
- Moves the provider selector before the API key field.

**Pipeline snapshot:** [docs/pipelines/v0.4.0.md](docs/pipelines/v0.4.0.md)

### v0.3.0 — 2026-12-06

**Changes**

- Adds automated NVIDIA Nemotron research.
- Adds app-provided web-search and product-page inspection tools.
- Keeps the API key in memory only.

**Pipeline snapshot:** [docs/pipelines/v0.3.0.md](docs/pipelines/v0.3.0.md)

### v0.2.0 — 2026-12-06

**Changes**

- Adds API-key-free public web research.
- Adds product-page structured price and availability reads.
- Exports research leads for review.

**Pipeline snapshot:** [docs/pipelines/v0.2.0.md](docs/pipelines/v0.2.0.md)

### v0.1.0 — 2026-12-06

**Changes**

- Initial installable release.
- Product research through the OpenAI API.
- Windows and Linux portable builds with SHA-256 checksums.

**Pipeline snapshot:** [docs/pipelines/v0.1.0.md](docs/pipelines/v0.1.0.md)