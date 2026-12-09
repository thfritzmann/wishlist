# Recommendations

This document explains the most reliable way to meet the app's goals and the
limits of the current no-key scraping approach.

## Status in 2.0.1

- **Done:** headless Chromium page access, marketplace-library routing over 540
  sources, GTIN/UPC/MPN matching, deterministic link repair, verified two-option
  repair, Telegram notifications, updater relaunch fix, Joplin publishing.
- **Deferred:** eBay Browse / Amazon PA-API / Best Buy / Walmart adapters (need
  credentials), Google Shopping via SerpAPI, Keepa price history, code signing.
- **Next:** price-history storage and charts, a match-confidence column,
  scheduled headless runs, price-drop alerts.

## 1. Finding better prices

The current app uses public search engines, Bing Shopping offers, and direct
retailer page reads. That is useful for a desktop app with no accounts, but it is
not a complete market scan. To consistently find the best price, add official
data sources behind a provider interface.

### Retailer and marketplace APIs

| Source | Best use | Notes |
| --- | --- | --- |
| Amazon Product Advertising API | Amazon prices and availability | Requires an Amazon Associates account and API eligibility. |
| eBay Browse API | New, used, and refurbished listings | Supports condition filters; good for exact-item used prices. |
| Walmart Affiliate/Developer APIs | Walmart item price and stock | Requires an affiliate/developer account. |
| Target RedSky (already used) | Target store and online prices | Public web API; may change without notice. |
| B&H affiliate/product feed | B&H prices and stock | Feed access is more stable than page scraping. |
| Best Buy Products API | Electronics and accessories | Requires an API key. |
| Etsy Open API v3 | Handmade and vintage items | Requires an app key. |
| iHerb/Vitacost affiliate feeds | Personal-care products | Affiliate feeds often include price and stock. |

### Multi-merchant price comparison

- **Google Shopping** through SerpAPI, DataForSEO, or a similar licensed
  shopping API. This is the closest match to “scour all options.”
- **Bing Shopping** (already used) is a useful no-key fallback, but it is not a
  complete catalog and its result set varies by query.
- **Keepa** and **CamelCamelCamel** for Amazon price history and alerts.
- **Shopping.com**, **PriceGrabber**, and affiliate networks for additional
  merchant coverage.

### Used and refurbished

- **eBay Browse API** for condition-filtered used/refurbished listings.
- **Back Market API** for refurbished electronics.
- **Swappa**, **Poshmark**, **Mercari**, and **Whatnot** where partner APIs or
  affiliate feeds are available.

### Product matching

To keep “same product” truly exact, match on identifiers rather than titles:

1. GTIN/UPC/EAN
2. MPN or manufacturer model
3. ASIN, TCIN, Walmart item ID, eBay item ID
4. Brand + model + size/variant/flavor

Reject a candidate when the variant differs (for example, a different scent,
size, pack count, or generation). The current title-similarity classifier is a
fallback only.

### Personal care and EWG

The pipeline requires EWG Verified alternatives for toiletries. Use EWG's
official product records (or a licensed EWG feed) and match the exact product
name and variant. Do not treat a similar category product as EWG Verified unless
the exact record is present.

### Delivered cost

Compare **delivered totals**, not sticker prices:

- item price
- sales tax for the destination ZIP
- shipping for that merchant and order total
- membership/free-shipping thresholds
- condition (new, used, refurbished)

Keep the source, timestamp, and confidence for every offer so the output can be
audited.

## 2. Why the current approach misses options

Public search engines and retailer HTML are not product feeds. They can return:

- category pages instead of product pages,
- different variants or multipacks,
- stale snippets,
- bot challenges and rate limits,
- no result at all for a niche item.

The app now mitigates this with Bing Shopping, retailer adapters, relevance
filtering, retries, and automatic option filling, but a complete “all retailers”
scan requires the APIs and feeds above.

## 3. Installer and update reliability

Implemented in v0.7.0:

- Per-user Inno Setup installer, no administrator rights required.
- Updates log to `%APPDATA%\WishlistResearcher\update.log`.
- The updater verifies the new process stays running and rolls back to the
  previous version if it exits.
- A **Get installer** button opens the latest release page if self-update fails.

Recommended next steps:

1. **Code-sign** the executable and installer with an Authenticode certificate.
   This is the single biggest reduction in SmartScreen and antivirus failures.
2. Test an update from the previous release on a clean Windows VM, including a
   path with spaces and a non-admin user.
3. Prefer installer-based updates on Windows. Running the signed installer with
   `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART` is more reliable than replacing a
   running executable.
4. Keep the last known-good executable until the new process has stayed alive
   for several seconds (implemented).
5. Consider MSIX or a dedicated updater executable if automatic updates become a
   larger requirement.

## 4. Architecture recommendations

- Keep the Tkinter UI responsive by running research in a background worker
  queue (already done).
- Add a small local SQLite cache for product pages, offers, and price history.
- Split research providers into an interface: search, shopping catalog, retailer
  API, and page reader.
- Add a provenance object to every price: source, URL, timestamp, condition,
  confidence, and whether shipping/tax were estimated.
- Add a “why this option?” explanation to each bullet so the user can audit the
  match.
- Add integration tests with recorded fixtures for each retailer parser.

## 5. Suggested priority order

1. Get one licensed shopping API key (Google Shopping via SerpAPI or similar).
2. Add eBay Browse API for used/refurbished exact items.
3. Add Amazon PA-API and Walmart affiliate APIs.
4. Add GTIN-based product matching.
5. Code-sign the installer and portable executable.
6. Add price history and optional price-drop notifications.
