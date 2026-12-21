"""Better-price checks for newly discovered library sources.

When idle site discovery adds a shopping source, this module looks for the
user's tracked History products at that source through Shopify's keyless Global
Catalog, verifies each candidate product page with the same merchant-evidence
rules used by research, records genuinely cheaper verified offers in History,
and prepares Telegram alert payloads. It never touches Tk; the desktop owns
scheduling, cancellation and display.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.parse
from contextlib import closing
from datetime import datetime, timezone

import marketplace_library
import notifications
import price_history
import price_tracking
import telegram_format

MAX_SOURCES = 3
MAX_PRODUCTS_PER_SOURCE = 3
MAX_PAGES_PER_PRODUCT = 2
MAX_PRODUCT_ATTEMPTS = 2
MAX_CONSECUTIVE_FAILURES = 2
MAX_SECONDS = 60.0
MIN_TITLE_COVERAGE = 0.6
MIN_CANDIDATE_PRECISION = 0.8


def _app():
    import wishlist_app

    return wishlist_app


def _clean(value, limit=200):
    return ' '.join(str(value or '').split())[:limit]


def _canonical(host):
    value = str(host or '').strip().lower().rstrip('.')
    if value.startswith('www.'):
        value = value[4:]
    if (not value or len(value) > 253 or '..' in value or not re.fullmatch(r'[a-z0-9.-]+', value)
            or '.' not in value):
        return ''
    return value


def _money(value):
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _identity(watch):
    raw = watch.get('identity_json') if isinstance(watch, dict) else None
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _watch_labels(watch, identity):
    text = ' '.join(part for part in (watch.get('title'), identity.get('title')) if part)
    try:
        return marketplace_library.infer_categories(text)
    except Exception:
        return set()


def _original_for_match(watch, identity):
    """Build the original-product shape used by wishlist_app evidence helpers."""
    return {
        'url': str(watch.get('url') or ''),
        'title': str(identity.get('title') or watch.get('title') or ''),
        'name': str(watch.get('title') or ''),
        'identifiers': identity.get('identifiers') or '',
        'variants': identity.get('variants') if isinstance(identity.get('variants'), dict) else {},
        'brand': str(identity.get('brand') or ''),
    }


def _query_for(watch, identity):
    title = str(identity.get('title') or watch.get('title') or '')
    title = re.sub(r'\s+', ' ', title).strip()
    title = re.sub(r'default\s+title\s*$', '', title, flags=re.IGNORECASE)
    return title[:140].rstrip()


def match_product(original, page):
    """Return ``'exact'``, ``'title'`` or ``''`` when a page is the tracked product.

    A shared strong identifier (GTIN/ISBN/MPN+model/brand) must match exactly.
    Without shared identifiers, the page title must cover most of the original
    title, be mostly contained in it, and agree on known variant attributes.
    """
    if not isinstance(original, dict) or not isinstance(page, dict):
        return ''
    app = _app()
    left, right = app._identity_fields(original), app._identity_fields(page)
    shared = left.keys() & right.keys()
    if any(left[key] != right[key] for key in shared):
        return ''
    if shared and app._exact_product_match(original, page):
        return 'exact'
    left_brand = str(original.get('brand') or '').strip().lower()
    right_brand = str(page.get('brand') or '').strip().lower()
    if left_brand and right_brand and left_brand != right_brand:
        return ''
    original_title = str(original.get('title') or '')
    candidate_title = str(page.get('title') or page.get('page_title') or '')
    if not original_title or not candidate_title:
        return ''
    left_tokens = app._title_tokens(original_title)
    right_tokens = app._title_tokens(candidate_title)
    if len(left_tokens) < 2 or not right_tokens:
        return ''
    shared_tokens = left_tokens & right_tokens
    if len(shared_tokens) < 2:
        return ''
    if len(shared_tokens) / len(left_tokens) < MIN_TITLE_COVERAGE:
        return ''
    if len(shared_tokens) / len(right_tokens) < MIN_CANDIDATE_PRECISION:
        return ''
    left_variants, right_variants = app._variant_fields(original), app._variant_fields(page)
    if any(left_variants[key] != right_variants[key] for key in left_variants.keys() | right_variants.keys()):
        return ''
    return 'title'


def _delivered_total(app, url, price, quantity, tax_rate, shipping):
    subtotal = price * quantity
    try:
        estimate = app.delivered_estimate(url, subtotal, tax_rate)
        if shipping is not None:
            estimate = dict(estimate)
            estimate['delivered_total'] = round(subtotal * (1 + tax_rate / 100) + float(shipping), 2)
    except Exception:
        return None
    return _money(estimate.get('delivered_total'))


def _offer_key(app, url):
    try:
        return app._similar_url_key(url)
    except Exception:
        return _clean(url, 4096)


def _candidate_title_relevant(app, query, candidate):
    """Cheap pre-filter before fetching a page for an unrelated catalog fallback."""
    title = str(candidate.get('title') or '').strip()
    if not title or not query:
        return True
    try:
        left, right = app._title_tokens(query), app._title_tokens(title)
    except Exception:
        return True
    if not left or not right:
        return True
    return bool(left & right)


def _recorded_urls(path=None):
    """One query for every URL already stored in History points."""
    try:
        with closing(price_history.connect(path)) as db:
            return {str(row[0]) for row in db.execute(
                "SELECT DISTINCT url FROM points WHERE url IS NOT NULL AND url != ''")}
    except Exception:
        return set()


def _already_recorded(url, path=None):
    target = ' '.join(str(url or '').split()).strip()
    if not target:
        return False
    try:
        with closing(price_history.connect(path)) as db:
            return db.execute('SELECT 1 FROM points WHERE url=? LIMIT 1', (target,)).fetchone() is not None
    except Exception:
        return False


def _telegram_target(settings):
    settings = settings if isinstance(settings, dict) else {}
    if not settings.get('telegram_notify', True):
        return None
    try:
        token = notifications.load_secret('telegram-bot-token')
        chat = str(settings.get('telegram_chat_id') or '').strip()
        if not token or not chat or chat not in notifications.allowed_chat_ids():
            return None
        return token, chat
    except Exception:
        return None


def _rate_limited(exc):
    try:
        import site_catalog
        if site_catalog.is_rate_limit_error(exc):
            return True
    except Exception:
        pass
    text = str(exc or '').lower()
    return 'refused the query' in text or 'cooling down' in text or 'http 429' in text or 'http 503' in text


def _cooldown_seconds(exc=None):
    try:
        import site_catalog
        remaining = site_catalog.catalog_cooldown_remaining()
        if remaining <= 0 and exc is not None and site_catalog.is_rate_limit_error(exc):
            remaining = getattr(site_catalog, '_CATALOG_BACKOFF', 60.0) or 60.0
    except Exception:
        remaining = 60.0
    return max(1, int(math.ceil(remaining)))


def _failure_reason(exc):
    text = ' '.join(str(exc or '').split())
    return (type(exc).__name__ + ': ' + text)[:140] if text else type(exc).__name__


def checked_sources(path=None):
    """Hosts whose new-source better-price check already completed."""
    try:
        with closing(price_history.connect(path)) as db:
            return {str(row[0]) for row in db.execute('SELECT host FROM source_check_state')}
    except Exception:
        return set()


def mark_source_checked(host, path=None):
    host = _canonical(host)
    if not host:
        return
    try:
        with closing(price_history.connect(path)) as db:
            db.execute('INSERT OR REPLACE INTO source_check_state(host, checked_utc) VALUES(?,?)',
                       (host, datetime.now(timezone.utc).isoformat(timespec='seconds')))
            db.commit()
    except Exception:
        pass


def _progress_map(host, path=None):
    """Return {product_key: (attempts, done)} for a source host."""
    host = _canonical(host)
    if not host:
        return {}
    try:
        with closing(price_history.connect(path)) as db:
            rows = db.execute(
                'SELECT product_key, COALESCE(attempts, 1), COALESCE(done, 1) '
                'FROM source_check_progress WHERE host=?', (host,)).fetchall()
        return {str(row[0]): (int(row[1] or 0), bool(row[2])) for row in rows}
    except Exception:
        return {}


def checked_products(host, path=None):
    """Product keys already fully checked for better prices at a source host."""
    return {key for key, (_, done) in _progress_map(host, path).items() if done}


def record_product_attempt(host, product_key, *, done, path=None):
    """Record one product attempt; ``done`` means no further retry is needed."""
    host = _canonical(host)
    key = str(product_key or '')
    if not host or not key:
        return
    try:
        with closing(price_history.connect(path)) as db:
            db.execute(
                'INSERT INTO source_check_progress(host, product_key, checked_utc, attempts, done) '
                'VALUES(?,?,?,1,?) ON CONFLICT(host, product_key) DO UPDATE SET '
                'attempts=COALESCE(source_check_progress.attempts, 0) + 1, '
                'checked_utc=excluded.checked_utc, done=excluded.done',
                (host, key, datetime.now(timezone.utc).isoformat(timespec='seconds'), 1 if done else 0))
            db.commit()
    except Exception:
        pass


def mark_product_checked(host, product_key, path=None):
    record_product_attempt(host, product_key, done=True, path=path)


def pending_sources(path=None, site_path=None):
    """Discovered library sources that have not been checked for better prices."""
    try:
        import site_catalog
        sites = site_catalog.discovered_sites(site_path)
    except Exception:
        return []
    checked = checked_sources(path)
    output = []
    for site in sites:
        if not isinstance(site, dict):
            continue
        host = _canonical(site.get('host'))
        if host and host not in checked:
            output.append({**site, 'host': host})
    return output


def _default_search(host, query, limit):
    import site_catalog
    return site_catalog.search_shop_products(host, query, limit=limit)


def _default_fetch(url, zipcode):
    import web_research
    return web_research.fetch_product_page(url, zipcode)


def check_new_sources(sources, *, settings=None, path=None, progress=None, cancelled=lambda: False,
                      search_shop=None, fetcher=None, sender=None, now=None,
                      time_budget=None, clock=time.monotonic) -> dict:
    """Look for cheaper verified tracked products at newly discovered sources.

    ``sources`` are dicts with ``host`` and ``categories`` (the records emitted
    by ``site_catalog.discover_once``). Each idle pass works through a bounded
    batch per source inside a time budget and remembers per-product attempts,
    so larger watchlists finish over later idle cycles without repeating work,
    transient catalog failures do not starve the rest of the list, and a
    provider rate-limit pauses the whole pass instead of hammering the API.
    Returns a summary and updates History plus optional Telegram alerts for
    verified cheaper offers.
    """
    summary = dict(sources_checked=0, products_checked=0, pages_checked=0, better_prices=0,
                   history_added=0, alerts_sent=0, skipped=0, errors=[], findings=[],
                   throttled=False, retry_after=0)

    def emit(message, **fields):
        if progress is not None:
            try:
                progress({'stage': 'source_check', 'message': str(message), **fields})
            except Exception:
                pass

    already_checked = checked_sources(path)
    clean_sources, seen_hosts = [], set()
    for source in sources or []:
        if not isinstance(source, dict):
            continue
        host = _canonical(source.get('host'))
        if not host or host in seen_hosts or host in already_checked:
            continue
        seen_hosts.add(host)
        clean_sources.append((host, source))
        if len(clean_sources) >= MAX_SOURCES:
            break
    if not clean_sources:
        return summary

    try:
        import site_catalog
        remaining = site_catalog.catalog_cooldown_remaining()
    except Exception:
        remaining = 0.0
    if remaining > 0:
        summary['throttled'] = True
        summary['retry_after'] = max(1, int(math.ceil(remaining)))
        emit(f'Shopify Catalog asked the app to slow down; new-source checks resume in about '
             f'{max(1, int(math.ceil(remaining / 60)))} min.')
        return summary

    settings = dict(settings) if isinstance(settings, dict) else {}
    try:
        watches = price_tracking.list_tracked(path=path)
    except Exception as exc:
        summary['errors'].append('History is unavailable: ' + str(exc)[:160])
        emit('New-source price check skipped: History is unavailable.')
        return summary
    usable = []
    for watch in watches:
        if not isinstance(watch, dict) or _money(watch.get('baseline_total')) is None:
            continue
        watch_key = str(watch.get('key') or watch.get('product_key') or '')
        if not watch_key:
            continue
        try:
            watch_host = _canonical(urllib.parse.urlsplit(str(watch.get('url') or '')).hostname or '')
        except ValueError:
            continue
        if watch_host:
            usable.append((watch, watch_host, watch_key, _watch_labels(watch, _identity(watch))))

    try:
        recorded_urls = _recorded_urls(path)
    except Exception:
        recorded_urls = set()
    try:
        best_offers = price_tracking.best_offers(path)
    except Exception:
        best_offers = {}

    search_shop = search_shop or _default_search
    fetcher = fetcher or _default_fetch
    sender = sender if sender is not None else notifications.send_message
    target = _telegram_target(settings)
    now = now or datetime.now().astimezone()
    stamp = now.astimezone(timezone.utc).isoformat(timespec='seconds')
    telegram_note = False
    total_sources = len(clean_sources)
    deadline = clock() + float(MAX_SECONDS if time_budget is None else time_budget)
    throttled = budget_hit = False

    def stop_requested():
        return bool(cancelled()) or clock() >= deadline

    for source_index, (host, source) in enumerate(clean_sources):
        if stop_requested() or throttled:
            break
        summary['sources_checked'] += 1
        categories = {str(label).strip().lower()
                      for label in (source.get('categories') or []) if isinstance(label, str)}
        done_map = _progress_map(host, path)
        confirmed, uncategorized = [], []
        for watch, watch_host, watch_key, labels in usable:
            if watch_host == host:
                continue
            attempts, done = done_map.get(watch_key, (0, False))
            if done:
                continue
            entry = (attempts, watch, watch_key)
            if not categories or (labels & categories):
                confirmed.append(entry)
            elif labels:
                continue
            else:
                # Unknown product category: still check it, after likely matches.
                uncategorized.append(entry)
        confirmed.sort(key=lambda item: item[0])
        uncategorized.sort(key=lambda item: item[0])
        matching = confirmed + uncategorized
        if not matching:
            summary['skipped'] += 1
            emit(f'New source {host}: no tracked products left to check.', host=host,
                 completed=source_index, total=total_sources)
            mark_source_checked(host, path)
            continue
        batch, remaining = matching[:MAX_PRODUCTS_PER_SOURCE], matching[MAX_PRODUCTS_PER_SOURCE:]
        emit(f'New source {host}: {len(matching)} tracked product(s) eligible '
             f'({len(confirmed)} category match(es)); checking {len(batch)} now'
             + (f' ({len(remaining)} left for a later idle pass).' if remaining else '.'),
             host=host, completed=source_index, total=total_sources)
        needs_retry = 0
        consecutive_failures = 0
        incomplete = False
        for attempts_before, watch, watch_key in batch:
            if stop_requested():
                budget_hit = budget_hit or (not cancelled() and clock() >= deadline)
                incomplete = True
                break
            summary['products_checked'] += 1
            identity = _identity(watch)
            original = _original_for_match(watch, identity)
            query = _query_for(watch, identity)
            product_label = _clean(watch.get('title') or identity.get('title') or 'tracked product', 120)
            emit(f'Checking {product_label} at {host}…', host=host,
                 completed=source_index, total=total_sources)
            if not query:
                record_product_attempt(host, watch_key, done=True, path=path)
                continue
            try:
                candidates = list(search_shop(host, query, MAX_PAGES_PER_PRODUCT) or [])
            except Exception as exc:
                if _rate_limited(exc):
                    throttled = True
                    summary['throttled'] = True
                    summary['retry_after'] = _cooldown_seconds(exc)
                    emit(f'Shopify Catalog rate-limited new-source checks at {host}; pausing until the '
                         f'cooldown ends (about {max(1, int(math.ceil(summary["retry_after"] / 60)))} min).')
                    incomplete = True
                    break
                attempts = attempts_before + 1
                exhausted = attempts >= MAX_PRODUCT_ATTEMPTS
                record_product_attempt(host, watch_key, done=exhausted, path=path)
                if not exhausted:
                    needs_retry += 1
                summary['errors'].append(
                    f'Catalog search failed for {product_label} at {host}: {_failure_reason(exc)}')
                consecutive_failures += 1
                emit(f'Catalog search unavailable for {product_label} at {host} ({_failure_reason(exc)}); '
                     + ('it will retry on a later idle pass.' if not exhausted
                        else f'giving up after {MAX_PRODUCT_ATTEMPTS} attempts.'),
                     host=host, completed=source_index, total=total_sources)
                if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    emit(f'Repeated catalog search failures at {host}; pausing this source until the next idle pass.',
                         host=host, completed=source_index, total=total_sources)
                    incomplete = True
                    break
                continue
            consecutive_failures = 0
            stopped_early = False
            page_attempts = 0
            for candidate in candidates[:200]:
                if page_attempts >= MAX_PAGES_PER_PRODUCT:
                    break
                if stop_requested():
                    stopped_early = True
                    budget_hit = budget_hit or (not cancelled() and clock() >= deadline)
                    break
                if not isinstance(candidate, dict):
                    continue
                try:
                    url = str(candidate.get('url') or '')
                    parsed = urllib.parse.urlsplit(url)
                    if parsed.scheme.lower() != 'https' or _canonical(parsed.hostname or '') != host:
                        continue
                except ValueError:
                    continue
                try:
                    app = _app()
                except Exception:
                    app = None
                if app is not None and not _candidate_title_relevant(app, query, candidate):
                    continue
                if url in recorded_urls:
                    summary['skipped'] += 1
                    continue
                zipcode = str(watch.get('zipcode') or settings.get('zipcode') or '')
                page_attempts += 1
                try:
                    page = fetcher(url, zipcode)
                except Exception:
                    page = {'url': url, 'verification_state': 'unknown', 'error': 'page fetch failed'}
                summary['pages_checked'] += 1
                if not isinstance(page, dict):
                    continue
                try:
                    app = _app()
                    price = app._page_price(page)
                    if (not app._merchant_evidence(page) or not app._usd_original(page)
                            or not app._available(page) or price is None):
                        continue
                    match = match_product(original, page)
                    if not match:
                        continue
                    quantity = max(1, int(watch.get('quantity') or 1))
                    tax_rate = float(watch.get('tax_rate') or 0)
                    shipping = watch.get('shipping')
                    new_total = _delivered_total(app, url, price, quantity, tax_rate, shipping)
                    if new_total is None:
                        continue
                    old_total = _money(watch.get('baseline_total'))
                    previous = best_offers.get(watch_key)
                    previous_best = old_total
                    if isinstance(previous, dict):
                        recorded_total = _money(previous.get('total'))
                        if recorded_total is not None and recorded_total < previous_best:
                            previous_best = recorded_total
                    if new_total >= previous_best - 0.005:
                        continue
                    offer_title = _clean(page.get('title') or page.get('page_title')
                                         or candidate.get('title') or original['title']) or product_label
                    offer_key = _offer_key(app, url)
                    kind = price_history.KIND_SAME if match == 'exact' else price_history.KIND_SIMILAR
                    point = {
                        'product_key': offer_key,
                        'url': url,
                        'title': offer_title,
                        'section': watch.get('section') or '',
                        'kind': kind,
                        'vendor': host,
                        'item_price': price,
                        'delivered_total': new_total,
                        'quantity': quantity,
                        'zipcode': zipcode,
                        'tax_rate': tax_rate,
                        'shipping': shipping,
                        'currency': 'USD',
                        'verification_state': 'merchant',
                        'reenroll': True,
                        'identifiers': page.get('identifiers') or '',
                        'variants': page.get('variants') if isinstance(page.get('variants'), dict) else {},
                        'brand': str(page.get('brand') or ''),
                        'source_url': str(watch.get('url') or ''),
                    }
                    saved = price_history.record_run([point], provider='New-source price check',
                                                     source_name='New source · ' + host, path=path)
                    if saved.get('points'):
                        summary['history_added'] += int(saved.get('points') or 0)
                    recorded_urls.add(url)
                    finding = dict(
                        host=host,
                        source_host=host,
                        product=str(watch.get('title') or original['title']),
                        product_url=str(watch.get('url') or ''),
                        offer_url=url,
                        offer_title=offer_title,
                        price=price,
                        old_total=previous_best,
                        new_total=new_total,
                        quantity=quantity,
                        match='exact product match' if match == 'exact' else 'strong title match',
                        checked_at=stamp,
                        offer_key=offer_key,
                    )
                    summary['better_prices'] += 1
                    summary['findings'].append(finding)
                    offers_record = dict(total=new_total, host=host, url=url)
                    best_offers[watch_key] = offers_record
                    try:
                        price_tracking.record_best_offer(
                            watch_key, total=new_total, host=host, url=url,
                            status=f'Best found: ${new_total:,.2f} at {host}', path=path)
                    except Exception:
                        pass
                    emit(f'Better price found for {product_label} at {host}: '
                         f'${previous_best:,.2f} -> ${new_total:,.2f} delivered; added to History.',
                         host=host, completed=source_index, total=total_sources)
                    if target:
                        try:
                            sender(target[0], target[1], telegram_format.source_price_message(finding))
                            summary['alerts_sent'] += 1
                            emit(f'Telegram alert sent for {product_label} at {host}.',
                                 host=host, completed=source_index, total=total_sources)
                        except Exception as exc:
                            summary['errors'].append('Telegram alert failed: ' + str(exc)[:160])
                            emit(f'Telegram alert could not be sent for {product_label}.',
                                 host=host, completed=source_index, total=total_sources)
                    elif not telegram_note:
                        telegram_note = True
                        emit('Telegram alert not sent: add a bot token and allowed chat ID in the History tab.',
                             host=host, completed=source_index, total=total_sources)
                    break
                except Exception as exc:
                    summary['errors'].append('Candidate check failed: ' + str(exc)[:160])
                    continue
            if stopped_early:
                incomplete = True
                break
            record_product_attempt(host, watch_key, done=True, path=path)
        if not incomplete and not throttled and not budget_hit and not needs_retry and not remaining \
                and not stop_requested():
            mark_source_checked(host, path)

    if budget_hit and not throttled:
        emit('New-source price check reached its time budget; the remaining products resume on the next idle pass.',
             host='', completed=summary['sources_checked'], total=total_sources)
    emit(f"New-source price check finished · {summary['sources_checked']} source(s) · "
         f"{summary['pages_checked']} listing(s) checked · {summary['better_prices']} better price(s) · "
         f"{summary['alerts_sent']} Telegram alert(s).",
         host='', completed=summary['sources_checked'], total=total_sources)
    return summary
