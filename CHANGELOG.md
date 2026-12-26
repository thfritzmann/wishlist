# Changelog and Pipeline History

This is the active version-history document for Wishlist Researcher. It records
each released version, the user-visible changes, and the research pipeline used
by that version.

- Current version: **2.7.2**
- Current pipeline: [research_pipeline.md](research_pipeline.md)
- Pipeline snapshots: [docs/pipelines](docs/pipelines)
- Improvement recommendations: [RECOMMENDATIONS.md](RECOMMENDATIONS.md)

## Version history

### v2.7.2 — 2026-12-26

- Restore source section order: sections are no longer reordered by total price. Products within each section are sorted from the lowest delivered total to the highest (unpriced products last, ties keep source order). This applies to the research output, the published Joplin wishlist table, and tables imported from an earlier note.
- Fix duplicate products appearing on re-runs. Published tables now hyperlink only the product name; the image and price cells are plain, so scanning a published note finds exactly one product link per row. Markdown link parsing now ignores image embeds and resolves linked images (`[![alt](img)](product)`) to the outer product link, direct image-file URLs are never treated as products, and each Markdown table row counts as one product. Previously the linked image cell added the image URL as a second product, producing `!(Title` rows in `wishlist v13`.
- Existing product tables are normalized when published instead of duplicated: repeated `Name | Image | Price` header rows are collapsed to one, orphan header rows left from an earlier table layout are removed, rows are re-sorted by delivered total within each section, and image cells keep working (including Joplin `:/resource` images) without adding extra hyperlinks. Rendering is idempotent.
- Regression suite expanded to 650 tests, including link/image scanning, one-product-per-row table extraction, legacy linked-image table normalization, section-order preservation, table-row sorting, and a 2,000-product round-trip/dedupe stress test.

**Pipeline snapshot:** [docs/pipelines/v2.7.2.md](docs/pipelines/v2.7.2.md)

### v2.7.1 — 2026-12-26

- Sort wishlist sections from lowest to highest total price. Sections now appear in ascending order of their `— $X total` heading (computed from the section's verified delivered product totals when no heading total exists). Sections without a verified total keep their relative order after priced sections, equal totals keep their source order, and `need research` sections (and anything nested under them) stay in place and are never moved. Separators and trailing spacers move with their sections, so no dangling `* * *` markers are left behind.
- The same section ordering applies to the published Joplin wishlist table layout, so a table published from an older, unsorted note is also ordered lowest to highest.
- Regression suite expanded to 646 tests, including section ordering by heading total and product totals, ties, unpriced sections, `need research` protection, no-op behavior, and table sorting.

**Pipeline snapshot:** [docs/pipelines/v2.7.1.md](docs/pipelines/v2.7.1.md)

### v2.7.0 — 2026-12-26

- Add a cumulative **wishlist alternatives** note in Joplin. Every alternate product found during a run (wishlist similar alternates and better-price offers found while checking newly discovered library sources) is appended to the note, existing entries are kept across runs, and duplicate entries are never added. The note reuses an existing `wishlist alternates` note in the same notebook and migrates its legacy `(&)` bullets to the table layout on the next sync.
- Publish the wishlist note and the wishlist alternatives note in the same layout: a Markdown table per section with one product per row and **Name | Image | Price** columns. Every cell in a product row (name, image, price) is hyperlinked to the product page. Product images are extracted from the merchant page's JSON-LD Product data, Open Graph/Twitter metadata, product image candidates and merchant payloads (Target, Walmart, Amazon, Etsy, eBay); a product without an image shows a linked `No image` cell and an unpriced product shows a linked `—` cell.
- The canonical research output and Joplin version increment behavior are unchanged: `wishlist v6` bullet output with `(&)` alternates stays the working format, and the wishlist note itself now contains only wishlist products (alternates live in the alternatives note).
- Scope History to wishlist products only: alternate and new-source offers are no longer added to History as tracked rows. Existing non-original History rows, events and best-offer state are removed once by an automatic database migration. Better prices found at newly discovered sources still update the original History product's best-price status and send Telegram alerts, and are saved to the wishlist alternatives note.
- Alternative products that cannot be synced immediately (Joplin not configured or temporarily unavailable) are queued in the local History database and retried on the next sync. Headless `--joplin` publishes also sync the alternatives note.
- Regression suite expanded to 641 tests, including image extraction, table rendering and round-trip parsing, cumulative merge and dedupe, Joplin create/update/skip handling, pending retry queue, History originals-only migration, and source findings routed to the alternatives note.

**Pipeline snapshot:** [docs/pipelines/v2.7.0.md](docs/pipelines/v2.7.0.md)

### v2.6.7 — 2026-12-24

- Fix eBay listings exporting without a price. eBay blocks ordinary direct and headless-browser requests with a bot wall, so the app now uses a dedicated eBay adapter: direct item page first, then the item page through Google Translate across rotating target languages (`es`, `fr`, `de`, `pt`), then eBay's own search results page filtered to the exact item ID, then the headless browser. Prices are read from the listing's JSON-LD Product/Offer first, then eBay's embedded BuyBox price model or primary `x-price-primary` buy-box block; shipping, related-item and recommended-product prices are ignored, mismatched item IDs and bot walls are rejected, and rejected/ambiguous structured offers are never rescued.
- Fix missing prices persisting on reruns: page results with a verified price remain cached for 10 minutes, but failed or unpriced lookups now expire after 5 seconds instead of 10 minutes, so a transient bot wall, proxy throttle or timeout no longer poisons later stages of the same research run or an immediate rerun. Transient HTTP 408/425/429/5xx responses are retried with bounded backoff.
- Live verification: the reported eBay listing (item 267823592825) now resolves to `$580.00 USD` from eBay's primary Product/Offer in ~2 seconds, with a synthetic buy-box-only page and an exact-ID search-page fallback also covered. Regression suite expanded to 617 tests.

**Pipeline snapshot:** [docs/pipelines/v2.6.7.md](docs/pipelines/v2.6.7.md)

### v2.6.6 — 2026-12-24

- Completed research now publishes the wishlist to Joplin automatically when Joplin is configured, with a new **Automatically publish the wishlist to Joplin when research completes** toggle on the Joplin tab (on by default). Notes keep the existing version-increment behavior, and a publish that is requested while another Joplin publish is running is queued instead of dropped.
- The Telegram completion notification is sent after the automatic Joplin publish finishes and now includes the Joplin result (published note title and notebook, skipped reason, or failure detail). Automatic publish failures are reported in the status bar, Console and Telegram instead of blocking with a dialog.
- Regression suite expanded to 606 tests, including automatic Joplin publish, queueing, failure/skip handling, toggle persistence and the Telegram message content.

**Pipeline snapshot:** [docs/pipelines/v2.6.6.md](docs/pipelines/v2.6.6.md)

### v2.6.5 — 2026-12-24

- Add a **Dark mode** toggle in the app header. The choice is saved in settings and restored at startup, and switching applies immediately to every tab, text editor, Joplin preview, Console log, History list and price chart.
- Harden release publishing: the desktop release no longer waits for the macOS iPhone runner queue. The release attaches the iPhone companion IPA built from the same commit when it is available, and otherwise publishes the desktop assets with checksums.
- Regression suite expanded to 599 tests, including dark-mode palette, toggle persistence, startup restore, and release-workflow coverage.

**Pipeline snapshot:** [docs/pipelines/v2.6.5.md](docs/pipelines/v2.6.5.md)

### v2.6.4 — 2026-12-24

- Fix Target products exporting without prices when the RedSky API is blocked by PerimeterX (HTTP 435). The API route now fails fast on a bot-wall response and the app reads Target's crawler-rendered product page, which carries the full Product/Offer JSON-LD (title, USD price, availability, GTIN/SKU). Target fetches that previously took ~8 seconds now resolve in ~1.5 seconds.
- Fix Etsy listings exporting without prices when Etsy's HTML is blocked by DataDome. A dedicated Etsy adapter reads Etsy's own public listing API for the listing title, current promotional USD price, stock state, shop name and listing ID, and resolves `variation` selections through the public variations API while applying the listing's promotion ratio.
- Fix variant-priced products such as Pelican's `?sku=` URLs where JSON-LD only publishes a generic base price. When the requested SKU/variant is marked in the page HTML, the app reads that variant's own displayed product price (ignoring strikethrough/compare/unit/installment prices, other variants, and conflicting duplicate prices) instead of using the wrong base price or leaving the row blank.
- Live verification: all six reported listings now return clean titles and verified prices — Target Cocolab Cocofloss $9.99, Epsom Salt 4lb $3.79, Alessi Sea Salt $3.59; Etsy candle wicks $0.20, incense box $110.40 (20% promotional price); Pelican 1535 Reef Blue $314.95.
- Regression suite expanded to 595 tests, including Target crawler-page fallback/challenge rejection, Etsy listing/variation/stock/error handling, and variant-price isolation and ambiguity cases.

**Pipeline snapshot:** [docs/pipelines/v2.6.4.md](docs/pipelines/v2.6.4.md)

### v2.6.3 — 2026-12-24

- Fix Amazon listings that exported with blank prices. Amazon requests are now paced, retried when a captcha/robot-check page is returned (including large challenge pages that previously slipped past the size check), validated against the requested ASIN, and parsed from both mobile (`mobile_buybox_group_1`) and desktop (`priceToPay`, `corePriceDisplay_feature_div`, `priceblock_*`, `apex-pricetopay-value`) layouts. When the direct page and Jina Reader both fail, the real Amazon page is read through the Google Translate proxy as a last resort, always labeled as such.
- Live verification: all five reported Amazon links (`B0G7KM4HGF`, `B0G4SQTFJW`, `B0G3XVXX9J`, `B09VC9QZGD`, `B0BWYFD1SN`) now return clean product titles and verified prices ($19.95, $22.99, $24.99, $22.46, $10.98).
- Fix Joplin publishing appending duplicate version suffixes. When the source file name already carries a version (`wishlist v1`, `wishlist_v2`, `wishlist version 4`, or an already-duplicated `wishlist v1 v1`), the base name is separated from the existing version and the next version number is published (e.g. `wishlist v1` → `wishlist v2`) instead of creating `wishlist v1 v1`.
- Regression suite expanded to 582 tests, including Amazon link/challenge/proxy fallback and Joplin version-increment coverage.

**Pipeline snapshot:** [docs/pipelines/v2.6.3.md](docs/pipelines/v2.6.3.md)

### v2.6.2 — 2026-12-23

- Fix missing product prices across Walmart, Target, Etsy, eBay, Fanttik, Wolfbox and Denon, and never accept bot/error shell titles such as `Robot or human?`, `Error Page | eBay` or `etsy.com` as product titles. Titles now come from the real page heading or merchant structured Product data, falling back to the supplied label.
- Walmart pages are read through a plain mobile request, bypassing the browser/cookie challenge wall. The Target RedSky client now uses the full current API key, retries HTTP 435 with backoff, selects child-variant prices, and falls back to the same merchant API through Jina Reader. Etsy/eBay retry with fresh sessions; eBay merchant pages are also readable through a public translation proxy when the direct page is blocked.
- Fix false structured-data rejections: Shopify products with one Offer per variant now select the requested variant's own Offer, a shared Offer SKU no longer triggers a spurious model-token conflict, and sibling SKU/canonical Offer URLs (Denon's `300609-new.html` → `300609-01-00-101.html`) are accepted within the same product family while unrelated URLs remain rejected.
- Reject Jina Reader 403/CAPTCHA shells instead of using them as page evidence. If a live listing still cannot be verified, a recently verified History price (last 7 days) may be reused and clearly labeled `Last verified History price`; rejected/ambiguous results are never overridden.
- Live verification: all 10 previously blank products (including the two `Robot or human?` Walmart titles) now return clean titles, verified prices and delivered totals. Regression suite expanded to 571 tests.

**Pipeline snapshot:** [docs/pipelines/v2.6.2.md](docs/pipelines/v2.6.2.md)

### v2.6.1 — 2026-12-23

- Add a **Clear all** option to the History tab. After confirmation, it removes every tracked product, deletes all saved price observations and pending tracking alerts, clears per-product best-offer notes and new-source check progress, and refreshes History. Daily tracking settings and schedule are preserved, and researching a product again re-adds it.
- Add regression coverage for clearing all History state and for the confirmation/cancel/failure paths; full suite now 560 tests.

**Pipeline snapshot:** [docs/pipelines/v2.6.1.md](docs/pipelines/v2.6.1.md)

### v2.6.0 — 2026-12-23

- Export the Joplin `wishlist v6` format: product-page titles instead of generic labels, minimal lines, `$item price -> $delivered total delivered` (with `each` for quantities above one), and estimated tax/shipping so every priced product has a delivered total. If no USD price can be determined, the price is left blank after the em dash.
- Render alternates as indented, numbered `(&)` rows directly beneath each product, sorted by delivered total, up to ten, combining verified exact same-product offers with similar offers. When none are found, nothing is printed beneath the product (no status lines, shortfall notes or other fluff). Re-running exported v6 Markdown never re-imports `(&)` rows as source products, including flattened or pasted-back rows.
- Expand price extraction: JSON-LD `ProductGroup` default/first variant selection, SKU-matched multi-offer products, Jina Reader text price heuristics, embedded prices and conservative visible-price fallback. Rejected or ambiguous structured prices remain blank and cannot be rescued by fallback prices.
- Add Bing Shopping as a fallback lead source when general search returns fewer than ten alternate candidates; snippet prices are never trusted and every offer is still fetched and verified.
- Preserve v6 section separators (`* * *`), protected `need research` sections, source notes and duplicate-URL quantity rows through finalization and sorting.
- Speed up finalization and shipping estimates by caching screened marketplace sources and the merged discovery lookup by SQLite file signature; a 100-product, ten-alternate-each stress test now completes in about two seconds instead of about forty.
- Expand the offline regression suite to 557 tests, including dedicated v6 format, round-trip, price-extraction, Bing fallback and 100-product stress coverage.

**Pipeline snapshot:** [docs/pipelines/v2.6.0.md](docs/pipelines/v2.6.0.md)

### v2.5.2 — 2026-12-21

- Fix Research-tab actions disappearing when the screen resolution is smaller, such as during a remote-desktop session. The Research tab now scrolls vertically, Research settings can be collapsed with a Show/Hide button (collapsed automatically when the window is short), and Export/Publish stay on the primary action row while the longer review action is shown only for web research notes.
- Keep the window inside the display when the resolution changes while the app is running: the app checks the screen size every few seconds, clamps the window size and position back on-screen, and lowers its minimum size for small remote desktops. Small screens no longer get a default window larger than the display.
- Reduce the Research text panes' minimum height so the action and progress rows fit without scrolling at 1024×768.

**Pipeline snapshot:** [docs/pipelines/v2.5.2.md](docs/pipelines/v2.5.2.md)

### v2.5.1 — 2026-12-20

- Fix new-source price checks that stalled after a few instant "Catalog search unavailable" failures. Catalog requests are now paced and shared between site discovery and source checks, with automatic exponential backoff on provider rate limits (HTTP 429/503), DNS caching and a bounded wait for the resolver. Transient failures retry once instead of being reported immediately.
- Make source checks keep making progress on larger watchlists: failed products are retried at most twice and then marked done so the first three products no longer starve the rest, each idle pass works within a 60-second budget, and the next idle pass resumes where the last one stopped. A provider rate limit pauses the whole pass instead of repeating a request for every product.
- Keep site discovery running while source checks are paused or slow, and show the next site-search time in a new **Console** → **Schedule** row so it is clear when the next idle search will run.
- Surface candidate-page rejection reasons in the Console as "Candidate notes" so discovery results are visible without opening the catalog.
- Complete a new best offer and its History status in one database write, and load recorded best offers in a single query for faster source checks.

**Pipeline snapshot:** [docs/pipelines/v2.5.1.md](docs/pipelines/v2.5.1.md)

### v2.5.0 — 2026-12-20

- When idle site discovery adds a new library source, automatically check it for cheaper verified offers among tracked History products. Category matches are checked first; products with unknown categories are also checked, and larger watchlists continue in bounded batches on later idle passes. Cheaper verified offers are added to History as tracked offers, the original row shows the best price found, and a Telegram alert is sent when notifications are configured.
- Add a **Console** tab that continuously shows current site-search and History activity, a timestamped log of site searches, new-source price checks, History updates and Telegram alerts, plus auto-scroll and Clear controls.

**Pipeline snapshot:** [docs/pipelines/v2.5.0.md](docs/pipelines/v2.5.0.md)

### v2.4.3 — 2026-12-20

- Fix "The search provider is rate-limiting site discovery": idle site discovery now finds product pages through Shopify's keyless Global Catalog first, so new shopping sites are discovered even when DuckDuckGo is challenging automated searches. DuckDuckGo remains a fallback.
- Share DuckDuckGo's bot-challenge cooldown between web research and site discovery, and pause the DuckDuckGo fallback after a challenge instead of probing it on every idle cycle.

**Pipeline snapshot:** [docs/pipelines/v2.4.3.md](docs/pipelines/v2.4.3.md)

### v2.4.2 — 2026-12-20

- Fix the taskbar icon after an in-place update: the app now sets an explicit Windows AppUserModelID (shared with the installer shortcuts), refreshes the shell icon cache once per version with `SHChangeNotify`, and Setup/Uninstall refresh Explorer's icon cache (`ChangesAssociations=yes`), so the taskbar replaces the previous build's cached icon.
- Fix idle site discovery ("Site discovery could not complete"): the search step no longer applies the search provider's crawler robots policy, sends the referer that avoids a challenge redirect, drops listing pages and provider ad links from candidates, rotates hosted-storefront product queries, and renders refused or challenged pages with the app's headless browser.
- Judge product stock from the structured Offer availability plus a visible add-to-cart control instead of rejecting any page that mentions "sold out"; product pages up to the app's 4 MB page limit are screened.
- Report a rate-limited search as "The search provider is rate-limiting site discovery; it will retry later." with a 30-minute backoff, and report sites added before the time budget expired.

**Pipeline snapshot:** [docs/pipelines/v2.4.2.md](docs/pipelines/v2.4.2.md)

### v2.4.1 — 2026-12-20

- Fix the Windows title-bar and taskbar icon; the window icon is now set with `wm iconbitmap` given the `.ico` path, because `iconphoto` and `iconbitmap(default=...)` left the default Tk feather icon in place.
- Keep the footer update buttons and the research action row visible in short windows: the footer, progress row and action buttons are packed from the bottom before the expanding text panes, and the text panes request a smaller default height.
- Open the window at a screen-aware size and position (up to 1280×980, centred, clear of the taskbar) so the research panes keep usable height and nothing falls off-screen.

**Pipeline snapshot:** [docs/pipelines/v2.4.1.md](docs/pipelines/v2.4.1.md)

### v2.4.0 — 2026-12-20

- Fix the in-app Windows update: the PowerShell helper is now started with `CREATE_NO_WINDOW` only. Adding `DETACHED_PROCESS` made `powershell.exe` exit with code 0 without running the helper, so the app closed, nothing was installed and it did not reopen.
- Confirm the helper has logged that it is running before the app closes; if it never starts, the app stays open, shows the error with the update log path, clears the pending-update marker and re-enables **Install update**.
- Stop the helper from opening a second app window when Setup has already reopened the app after a silent install.
- Add app artwork: a gradient magnifier-and-heart icon with a multi-size `.ico` for the executable, installer and window, a header logo and accent bar in the desktop UI, and an iOS AppIcon asset catalog for the iPhone companion; the frozen-build check now requires the icon assets.
- Installer wizard and Add/Remove Programs entries use the new icon (`SetupIconFile`).

**Pipeline snapshot:** [docs/pipelines/v2.4.0.md](docs/pipelines/v2.4.0.md)

### v2.3.0 — 2026-12-14

- Find a separately verified seller of the exact product alongside up to ten genuinely different alternatives; exclude original listing aliases and matching original products from alternatives.
- Add real research and History progress indicators and refresh the desktop interface.
- Discover and categorize screened shopping websites while the app is open and idle, yielding to foreground research and price checks.
- Check tracked prices hourly while open, preserve the independent daily Windows check, and send prompt verified-drop alerts with original/new prices, delivered estimates and direct product links.
- Send daily price-change and shopping-site-count summaries, with unavailable counts labeled honestly.
- Add an optional paired iPhone companion with shared History, research, progress and offline reading. The connection starts only when enabled in the desktop app; SideStore handles signing the device IPA.
- Require successful desktop and iPhone builds before publication; support a build-only release-candidate check.

**Pipeline snapshot:** [docs/pipelines/v2.3.0.md](docs/pipelines/v2.3.0.md)

### v2.2.0 — 2026-12-10

- Replace exact-match and single-alternative research with up to ten verified similar offers ranked by estimated delivered cost, while preserving price, quantity and section-total formatting.
- Reject non-product pages, unavailable stock and unverified prices; explain when fewer than ten similar offers can be verified.
- Track researched products and similar offers independently, with daily direct-page price checks, Telegram increase/decrease alerts, and searchable History with removal controls.
- Move daily tracking controls into History and remove the Pipeline and Schedule tabs. Keep existing headless research commands compatible.

**Pipeline snapshot:** [docs/pipelines/v2.2.0.md](docs/pipelines/v2.2.0.md)


### v2.1.4 — 2026-12-09

- Retain two indented results for every researched product: another seller of the same product and a suitable alternative, or a specific verification explanation.
- Keep verified offers even when they are not cheaper. Distinguish checked-source no-cheaper results from incomplete comparisons, blocked pages, missing prices, and certification limits.
- Research candidates even when the original price is unknown; keep bounded per-product search budgets and run-local caching.
- Preserve product names and observed barcode spelling in precise purchase queries, include a plain product-name query, prioritize closer title matches and varied merchant hosts, use the enabled headless browser when HTTP option searches fail, reject unresolved search/ad redirects, and recognize Sweetwater product listing URLs.
- Bind structured prices to the requested product and variant; reject accessory/recommendation prices and ambiguous minimum-price fallbacks. Preserve valid USD amounts and explain unverifiable prices.
- Preserve original links, notes, quantities and excluded sections through batching and final assembly. Remove generated formatting commentary while retaining user notes.
- Add regression fixtures for offer coverage on 1, 3, 4, 8 and 100 products, exact price selection, non-cheaper offers, and honest failure explanations.

**Pipeline snapshot:** [docs/pipelines/v2.1.4.md](docs/pipelines/v2.1.4.md)


### v2.1.3 — 2026-12-09

**Packaging verification**

- Corrects the build checker's obsolete `common/linux` lookup. Selenium 4.54
  ships its Linux manager under `linux-x86_64` or `linux-arm64`; the binary was
  already bundled. Verification now uses Selenium's own local path resolver.
- Leaves the core research behavior and pipeline unchanged from v2.1.2. This
  packaging correction does not claim a new live research validation.
- The v2.1.2 workflow failed Linux build verification. Its tag remains unchanged;
  the packaging correction is versioned separately as v2.1.3.

**Pipeline snapshot:** [docs/pipelines/v2.1.3.md](docs/pipelines/v2.1.3.md)

### v2.1.2 — 2026-12-09

**Fixes**

- Local research uses batches of up to three products, including plain URL,
  Markdown, and CSV lists. Source headings, context, product notes, exact URLs,
  and excluded “need research” sections survive drafting and merge repairs.
- Failed local batches can be split or retried within a bounded attempt count.
  Completed batches are retained; remaining failures are marked `UNRESOLVED`.
- Local requests use the configured endpoint and an explicit context/output
  budget. Textual tool-call responses receive a bounded correction attempt and
  are never executed as instructions.
- Verified original-page prices are retained through incomplete drafts, noisy
  tool payloads, angle-bracket links, bare URLs, and outer batch merges. Missing
  or unverified merchant evidence does not become a verified price.
- Cheaper-option research reuses evidence only within the current run and uses
  cooperative query, page, and time budgets. Options still require current
  merchant evidence, a lower delivered total, and the appropriate product match;
  personal-care alternatives require the exact official EWG record.
- Source notes and historical note prices no longer set product sort order or
  section totals. Old option subtrees are not copied into fresh research.

**Validation**

A controlled eight-link live run completed with Mellum at
`http://localhost:1235/v1`, 32,768 context tokens, an 8,192-token output budget,
model tools disabled, and a 300-second request timeout. The app performed page
retrieval and option validation. This validates that tested profile and input;
retailer access, cheaper-option availability, and other models can differ.

**Pipeline snapshot:** [docs/pipelines/v2.1.2.md](docs/pipelines/v2.1.2.md)

### v2.1.1 — 2026-12-08

**Fixes**

- Headless logging no longer crashes in a windowed build, where `sys.stdout` is
  `None`. The scheduled task and `--check` now always write to
  `scheduled-runs.log` even without a console.
- Duplicate observations in a single run are rejected by a unique index, and run
  timestamps keep microsecond precision so two runs in the same second still
  produce two chart points.

**Pipeline snapshot:** [docs/pipelines/v2.1.1.md](docs/pipelines/v2.1.1.md)

### v2.1.0 — 2026-12-08

**New: price history and charts**

- Every run now stores one observation per product and per verified option in a
  local SQLite file (`%APPDATA%\WishlistResearcher\history.db`), keyed by
  retailer product identity so a tracked item keeps its history across URL
  changes.
- New **History** tab: a table of tracked products with the latest delivered
  total, the change since the previous run, and the number of observations, plus
  a delivered-total line chart (original, same-product and alternative series)
  drawn on a plain Tk canvas — no matplotlib or numpy dependency.
- Observations older than 730 days are pruned automatically; **Clear history**
  removes everything.

**New: scheduled headless runs**

- New `--headless` mode (`WishlistResearcher.exe --headless --input ...`) runs
  the full pipeline without a window, writes `<input>-researched.md`, records
  price history, and can publish to Joplin (`--joplin`) and send the Telegram
  summary (`--notify`).
- New **Schedule** tab creates a per-user Windows Task Scheduler entry (daily,
  weekly, every N hours, or once) that runs the app headless. The task executes a
  generated `.cmd` launcher, so the command is short, inspectable, and not
  truncated by the Task Scheduler `/TR` limit.
- Buttons: create or update, run now, delete, show command (also shows the cron
  equivalent for Linux/macOS).
- Every headless run logs to `%APPDATA%\WishlistResearcher\scheduled-runs.log`.
- `--check` prints the resolved provider, model, ZIP, tax and history path
  without running research, which makes schedule debugging quick.

**Other**

- 12 new regression tests (history parsing, SQLite store, chart helpers,
  scheduler arguments and launcher generation); 51 tests in total.
- Build metadata adds the new modules and `--hidden-import headless`.

**Pipeline snapshot:** [docs/pipelines/v2.1.0.md](docs/pipelines/v2.1.0.md)

### v2.0.2 — 2026-12-08

**Fixes**

- Bot-challenge detection no longer treats every short page as blocked. A
  rendered page is only rejected when it is under 400 bytes, has no body, or its
  title is the bare domain, so small but valid product pages are parsed.
- Verified with an end-to-end browser test: a JSON-LD product page renders and
  returns price, availability, condition, GTIN, MPN and SKU.

**Pipeline snapshot:** [docs/pipelines/v2.0.2.md](docs/pipelines/v2.0.2.md)

### v2.0.1 — 2026-12-08

**Changes**

**Focus:** product pages are now read by a real browser, supplied links are never
lost, and the two requested cheaper options are actually produced.

**New: headless Chromium product-page access**

- Adds `wishlist_browser.py`: a pooled, headless Chrome/Edge (Selenium) page
  reader with an 8-minute response cache, bot-challenge detection, and automatic
  fallback to plain HTTP when no browser is available.
- Detects the installed browser version and downloads a matching driver, fixing
  "This version of ChromeDriver only supports Chrome version N".
- Every retailer adapter (Target, Walmart, Amazon, generic, eBay, Etsy and the
  smaller shops) now parses the rendered DOM instead of a raw HTTP response.
- Adds a per-run switch in **Research settings**: *Use headless Chrome for
  product pages*. Turning it off restores the HTTP-only behaviour.

**Fixed: "original-link check failed ... supplied product link(s) missing or changed"**

- Links are compared by normalized URL and retailer product ID, so tracking
  parameters, added slugs, `http`/`https`, `www.` and trailing slashes no longer
  count as a changed product.
- Adds a deterministic repair pass that runs before validation:
  - every supplied link is rewritten back onto its own top-level entry;
  - an entry the model invented is demoted to a cheaper-option bullet instead of
    failing the run;
  - a product the model dropped is re-inserted with the app's verified page data
    (price, delivered total, availability).
- The "Verified cheaper options: N same-product and M alternative" message is no
  longer treated as an error. Coverage is reported in the status bar and only a
  genuinely missing link raises a warning.

**New: real alternate-product search**

- Integrates `online_marketplace_library.md` (540 curated sources) as routing
  data: `marketplace_library.py` ranks domestic marketplaces, resale services and
  comparison sites for each product and generates `site:` searches against them.
- Alternative search now runs title queries, used/refurbished queries, Bing
  Shopping offers and marketplace-library `site:` queries, then verifies every
  candidate on its own product page (through the browser) before it is used.
- Uses GTIN/UPC/EAN/ISBN/MPN/SKU scraped from the original page when present.
- The routing rules and cost-normalisation formula are appended to every AI
  provider's prompt.

**New: Telegram notifications**

- Adds `notifications.py` with an allow-listed chat (only `9250414461`) and no
  incoming-message polling, so the bot cannot talk to anyone else.
- Adds **Send test notification** in Research settings.
- Optionally notifies when a research run finishes (product count, sections,
  validation notes).
- The bot token is stored in Windows Credential Manager via `keyring`, never in
  `settings.json`.

**Fixed: update installs, then the app never reopens**

- The app now hands the update to a detached PowerShell helper that waits for the
  app to exit, runs the installer silently, and starts the new build.
- Portable/Linux replacement retries the file swap for 20 seconds instead of
  failing on the first attempt.
- A `pending_update.json` marker is written before installing; on next start the
  app reports whether the update actually applied and points at the update log.
- Installer gains `AppMutex=WishlistResearcherAppMutex` (published by the app),
  a silent-mode relaunch entry, and setup logging.

**Other**

- Default local model is now `Llama-3-8B-Instruct-Q4_0`.
- Build metadata includes `online_marketplace_library.md` and the Selenium
  submodules; `requirements-build.txt` lists selenium, webdriver-manager, keyring.
- 14 new regression tests (URL identity, link repair, marketplace ranking,
  notification allow-list).

**Pipeline snapshot:** [docs/pipelines/v2.0.1.md](docs/pipelines/v2.0.1.md)

### v2.0.0 — 2026-12-08

**Changes**

- Adds Joplin publishing: every run creates a new note named `<file name> vN` in
  notebook **02 notes**, with a timestamp appended on duplicate titles, no tags,
  through the local Desktop Data API.
- Adds the Joplin notebook/note explorer with preview and *Import selected note*.
- Adds the local / OpenAI-compatible provider with model listing, a connection
  test, a configurable base URL, and per-section research for local models.
- Adds section totals (`## Section — $X.XX total`) and per-section sorting by
  cheapest delivered total.
- Adds delivered-total estimation (item + tax + shipping) with retailer shipping
  rules.
- Adds two-option repair: at most one cheaper same-product and one cheaper
  alternative per item, both required to be cheaper after tax and shipping.
- Adds secret storage for the SerpAPI key via Windows Credential Manager.
- Adds the Windows installer (Inno Setup) and in-app updater.
- Adds EWG record links for toiletry and personal-care alternatives.

**Not implemented in 2.0.0 (deferred, tracked in RECOMMENDATIONS.md)**

- Price-history charts and the 90-day price cache.
- Direct retailer API adapters (Amazon PA-API, eBay Browse, Walmart, Best Buy,
  Etsy, B&H, iHerb). eBay credentials are pending; the others wait on a decision.
- Code signing.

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
