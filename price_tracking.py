"""Persistent daily original-listing checks. No model calls or discovery searches."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import notifications
import price_history as history
import scheduler
import telegram_format
from research_progress import report as report_progress


def ensure_schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS watched_products (
      product_key TEXT PRIMARY KEY, title TEXT, url TEXT, section TEXT,
      quantity INTEGER DEFAULT 1, zipcode TEXT DEFAULT '', tax_rate REAL DEFAULT 0,
      shipping REAL, currency TEXT DEFAULT '', baseline_price REAL, baseline_total REAL,
      identity_json TEXT DEFAULT '{}', removed INTEGER DEFAULT 0, revision INTEGER DEFAULT 0,
      last_attempt TEXT DEFAULT '', last_seen TEXT DEFAULT '', status TEXT DEFAULT 'Awaiting first verified check',
      last_check_day TEXT DEFAULT '', observations INTEGER DEFAULT 0, change REAL);
    CREATE TABLE IF NOT EXISTS tracking_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS tracking_events (
      id TEXT PRIMARY KEY, product_key TEXT NOT NULL, payload TEXT NOT NULL,
      state TEXT DEFAULT 'pending', error TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS source_check_state (
      host TEXT PRIMARY KEY, checked_utc TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS source_check_progress (
      host TEXT NOT NULL, product_key TEXT NOT NULL, checked_utc TEXT NOT NULL,
      attempts INTEGER DEFAULT 1, done INTEGER DEFAULT 1,
      PRIMARY KEY(host, product_key));
    """)
    columns = {str(row[1]) for row in db.execute("PRAGMA table_info(source_check_progress)")}
    for name, definition in (('attempts', 'INTEGER DEFAULT 1'), ('done', 'INTEGER DEFAULT 1')):
        if name not in columns:
            try:
                db.execute(f"ALTER TABLE source_check_progress ADD COLUMN {name} {definition}")
            except sqlite3.OperationalError:
                pass  # Another connection added the column first.
    # One migration only; never reconstruct removed products from old observations.
    if not db.execute("SELECT 1 FROM tracking_state WHERE key='migrated'").fetchone():
        db.execute("BEGIN IMMEDIATE")
        try:
            if not db.execute("SELECT 1 FROM tracking_state WHERE key='migrated'").fetchone():
                db.execute("""INSERT OR IGNORE INTO watched_products(product_key,title,url,section,currency)
                  SELECT p.product_key,p.title,p.url,p.section,COALESCE(p.currency,'') FROM points p
                  WHERE p.kind='original' AND COALESCE(p.url,'')!='' AND p.id=(
                    SELECT MAX(q.id) FROM points q WHERE q.product_key=p.product_key AND q.kind='original')""")
                db.execute("INSERT INTO tracking_state VALUES('migrated','true')")
            db.commit()
        except Exception:
            db.rollback()
            raise
    _remove_non_original_history(db)


def _remove_non_original_history(db):
    """One-time cleanup: the History tab keeps only the wishlist's own products."""
    if db.execute("SELECT 1 FROM tracking_state WHERE key='history_originals_only'").fetchone():
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        if not db.execute("SELECT 1 FROM tracking_state WHERE key='history_originals_only'").fetchone():
            originals = {str(row[0]) for row in db.execute(
                "SELECT DISTINCT product_key FROM points WHERE kind='original'")}
            stray = {str(row[0]) for row in db.execute(
                "SELECT DISTINCT product_key FROM points WHERE kind!='original'")} - originals
            db.execute("DELETE FROM points WHERE kind!='original'")
            for key in stray:
                db.execute("DELETE FROM watched_products WHERE product_key=?", (key,))
                db.execute("DELETE FROM tracking_events WHERE product_key=?", (key,))
                db.execute("DELETE FROM tracking_state WHERE key=?", ('best_offer:' + key,))
            db.execute("DELETE FROM runs WHERE id NOT IN (SELECT DISTINCT run_id FROM points)")
            db.execute("INSERT OR REPLACE INTO tracking_state VALUES('history_originals_only','true')")
        db.commit()
    except Exception:
        db.rollback()
        raise


def _get(db, key, default=None):
    row = db.execute("SELECT value FROM tracking_state WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def _put(db, key, value):
    db.execute("INSERT OR REPLACE INTO tracking_state VALUES(?,?)", (key, json.dumps(value)))


def _money(value):
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def enroll(db, point):
    kind = point.get('kind', 'original')
    # History tracks only wishlist (original) products; alternates belong to the
    # cumulative wishlist alternatives note instead of becoming tracked rows.
    if kind != 'original' or not point.get('url'):
        return
    key = str(point['product_key'])
    old = db.execute("SELECT removed FROM watched_products WHERE product_key=?", (key,)).fetchone()
    if old and old['removed'] and not point.get('reenroll'):
        return
    quantity = max(1, min(1000, int(point.get('quantity') or 1)))
    tax = float(point.get('tax_rate') or 0)
    if not math.isfinite(tax) or not 0 <= tax <= 100:
        tax = 0
    price = _money(point.get('item_price'))
    total = _money(point.get('delivered_total'))
    verified = point.get('verification_state') == 'merchant' and point.get('currency') == 'USD' and price is not None and total is not None
    identity = {k: point[k] for k in ('identifiers', 'variants', 'brand', 'title') if k in point} if verified else {}
    db.execute("""INSERT INTO watched_products
        (product_key,title,url,section,quantity,zipcode,tax_rate,shipping,currency,baseline_price,baseline_total,identity_json)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(product_key) DO UPDATE SET
        title=excluded.title,url=excluded.url,section=excluded.section,quantity=excluded.quantity,
        zipcode=excluded.zipcode,tax_rate=excluded.tax_rate,shipping=excluded.shipping,
        baseline_price=CASE WHEN watched_products.quantity!=excluded.quantity OR watched_products.tax_rate!=excluded.tax_rate
          OR watched_products.zipcode!=excluded.zipcode OR watched_products.shipping IS NOT excluded.shipping
          OR watched_products.url!=excluded.url OR (excluded.identity_json!='{}' AND watched_products.identity_json!=excluded.identity_json)
          OR watched_products.removed=1 THEN excluded.baseline_price ELSE watched_products.baseline_price END,
        baseline_total=CASE WHEN watched_products.quantity!=excluded.quantity OR watched_products.tax_rate!=excluded.tax_rate
          OR watched_products.zipcode!=excluded.zipcode OR watched_products.shipping IS NOT excluded.shipping
          OR watched_products.url!=excluded.url OR (excluded.identity_json!='{}' AND watched_products.identity_json!=excluded.identity_json)
          OR watched_products.removed=1 THEN excluded.baseline_total ELSE watched_products.baseline_total END,
        identity_json=CASE WHEN watched_products.removed=1 OR watched_products.url!=excluded.url
          THEN excluded.identity_json WHEN excluded.identity_json!='{}' THEN excluded.identity_json ELSE watched_products.identity_json END,
        removed=0,revision=watched_products.revision+1""",
        (key, point.get('title', ''), point['url'], point.get('section', ''), quantity,
         point.get('zipcode', ''), tax, point.get('shipping'), point.get('currency', ''),
         price if verified else None, total if verified else None, json.dumps(identity)))


def last_verified_price(url, *, max_age_days=7, now=None, path=None):
    """Return the most recent verified History price for a listing, if fresh.

    Used only when a live page fetch is blocked or unavailable, so research can
    retain a recently verified merchant price instead of showing a blank row.
    """
    if not url:
        return None
    cutoff_now = now or datetime.now(timezone.utc)
    if cutoff_now.tzinfo is None:
        cutoff_now = cutoff_now.replace(tzinfo=timezone.utc)
    cutoff = cutoff_now - timedelta(days=max(0, float(max_age_days)))
    with closing(history.connect(path)) as db:
        rows = db.execute(
            "SELECT url,title,baseline_price,baseline_total,currency,last_seen,identity_json "
            "FROM watched_products WHERE removed=0 AND baseline_price IS NOT NULL "
            "AND baseline_total IS NOT NULL ORDER BY last_seen DESC"
        ).fetchall()
    candidates = [dict(row) for row in rows]
    match = next((row for row in candidates if row.get('url') == url), None)
    if match is None:
        try:
            from web_research import urls_equivalent
            match = next((row for row in candidates if urls_equivalent(row.get('url') or '', url)), None)
        except Exception:
            match = None
    if not match or str(match.get('currency') or '').upper() != 'USD':
        return None
    price = _money(match.get('baseline_price'))
    if price is None:
        return None
    seen = str(match.get('last_seen') or '')
    try:
        seen_at = datetime.fromisoformat(seen.replace('Z', '+00:00'))
        if seen_at.tzinfo is None:
            seen_at = seen_at.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None
    if seen_at < cutoff or seen_at > cutoff_now + timedelta(minutes=5):
        return None
    return {
        'url': match.get('url') or url,
        'title': match.get('title') or '',
        'price': price,
        'total': _money(match.get('baseline_total')),
        'currency': 'USD',
        'last_seen': seen,
        'identity_json': match.get('identity_json') or '{}',
    }


def list_tracked(query='', path=None):
    with closing(history.connect(path)) as db:
        rows = db.execute("SELECT * FROM watched_products WHERE removed=0 ORDER BY lower(section),lower(title)").fetchall()
    query = str(query or '').casefold().strip()
    output = []
    for row in rows:
        item = dict(row)
        if query and query not in ' '.join(str(item.get(k) or '') for k in ('title', 'url', 'section', 'product_key')).casefold():
            continue
        item.update(key=item['product_key'], latest_total=item['baseline_total'], item_price=item['baseline_price'])
        output.append(item)
    return output


def annotate_status(product_key, status, path=None):
    """Update a History row's status text without changing its tracked price."""
    with closing(history.connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('UPDATE watched_products SET status=? WHERE product_key=? AND removed=0',
                   (str(status or '')[:240], str(product_key)))
        db.commit()


def best_offer(product_key, path=None):
    """Return the best verified new-source offer recorded for a tracked product."""
    with closing(history.connect(path)) as db:
        value = _get(db, 'best_offer:' + str(product_key), None)
    return value if isinstance(value, dict) else None


def best_offers(path=None):
    """Load every recorded best new-source offer in one query."""
    output = {}
    with closing(history.connect(path)) as db:
        rows = db.execute("SELECT key, value FROM tracking_state WHERE key LIKE 'best_offer:%'").fetchall()
    for key, raw in rows:
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            output[str(key)[len('best_offer:'):]] = value
    return output


def alternative_urls(path=None):
    """URLs already saved to the wishlist alternatives note (for dedupe)."""
    with closing(history.connect(path)) as db:
        values = _get(db, 'alternative_urls', [])
    return {str(url) for url in values if url} if isinstance(values, list) else set()


def remember_alternative_urls(urls, path=None):
    """Remember alternative offer URLs without adding them to History."""
    clean = [str(url) for url in (urls or []) if url]
    if not clean:
        return
    with closing(history.connect(path)) as db:
        existing = _get(db, 'alternative_urls', [])
        merged = list(dict.fromkeys(([str(url) for url in existing] if isinstance(existing, list) else []) + clean))
        _put(db, 'alternative_urls', merged[-5000:])
        db.commit()


def pending_alternatives(path=None):
    """Alternates that still need to reach the wishlist alternatives note."""
    with closing(history.connect(path)) as db:
        values = _get(db, 'pending_alternatives', [])
    if not isinstance(values, list):
        return []
    return [dict(item) for item in values if isinstance(item, dict) and item.get('url')]


def queue_pending_alternatives(records, path=None):
    """Remember alternates until a Joplin alternatives update succeeds."""
    clean = [dict(record) for record in (records or [])
             if isinstance(record, dict) and record.get('url')]
    if not clean:
        return
    with closing(history.connect(path)) as db:
        existing = _get(db, 'pending_alternatives', [])
        existing = [item for item in existing if isinstance(item, dict)] if isinstance(existing, list) else []
        _put(db, 'pending_alternatives', (existing + clean)[-2000:])
        db.commit()


def clear_pending_alternatives(path=None):
    with closing(history.connect(path)) as db:
        _put(db, 'pending_alternatives', [])
        db.commit()


def record_best_offer(product_key, *, total, host, url, status=None, path=None):
    with closing(history.connect(path)) as db:
        _put(db, 'best_offer:' + str(product_key),
             dict(total=float(total), host=str(host)[:253], url=str(url)[:4096]))
        if status is not None:
            db.execute('UPDATE watched_products SET status=? WHERE product_key=? AND removed=0',
                       (str(status or '')[:240], str(product_key)))
        db.commit()


def remove_tracked(keys, path=None):
    count = 0
    with closing(history.connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        for key in set(keys):
            count += db.execute("UPDATE watched_products SET removed=1,revision=revision+1 WHERE product_key=? AND removed=0", (key,)).rowcount
            db.execute('DELETE FROM points WHERE product_key=?', (key,))
            db.execute('DELETE FROM tracking_events WHERE product_key=?', (key,))
        db.execute('DELETE FROM runs WHERE id NOT IN (SELECT DISTINCT run_id FROM points)')
        db.commit()
    return count


def get_settings(path=None):
    with closing(history.connect(path)) as db:
        return _get(db, 'settings', {'enabled': True, 'time': '07:00'})


def configure(enabled, time='07:00', path=None, exe=None, args=None):
    import re
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', str(time)):
        raise ValueError('Use a 24-hour time such as 07:00.')
    exe = exe or sys.executable
    if args is None:
        args = [] if getattr(sys, 'frozen', False) else [str(Path(__file__).with_name('wishlist_app.py'))]
    if scheduler.is_windows():
        scheduler.configure_tracking_task(exe, args, time, bool(enabled))
        detail = 'Daily Windows task configured (while signed in).'
    else:
        detail = 'App-open catch-up only; closed-app scheduling is Windows-only.'
    settings = {'enabled': bool(enabled), 'time': str(time)}
    with closing(history.connect(path)) as db:
        _put(db, 'settings', settings)
        _put(db, 'schedule_status', detail)
        db.commit()
    return {**settings, 'status': detail}


def status(path=None):
    with closing(history.connect(path)) as db:
        return {**_get(db, 'settings', {'enabled': True, 'time': '07:00'}),
                'last_day': _get(db, 'last_day', ''),
                'status': _get(db, 'last_summary', {}).get('status') or _get(db, 'schedule_status', 'Not checked yet'),
                'last_summary': _get(db, 'last_summary', {})}


def inspect_status(path=None):
    """Read-only CLI inspection, including an uninitialized installation."""
    import sqlite3
    target = Path(path) if path else history.default_db_path()
    result = {'enabled': True, 'time': '07:00', 'last_day': '', 'status': 'Not checked yet'}
    if not target.exists():
        return result
    try:
        with closing(sqlite3.connect(target.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            result.update(_get(db, 'settings', {}))
            result['last_day'] = _get(db, 'last_day', '')
            result['status'] = _get(db, 'last_summary', {}).get('status', 'Not checked yet')
    except sqlite3.Error:
        result['status'] = 'Daily tracking has not been initialized or history is unavailable.'
    return result


def _telegram_target(settings):
    token = notifications.load_secret('telegram-bot-token')
    chat = str(settings.get('telegram_chat_id') or '').strip()
    return (token, chat) if token and chat in notifications.allowed_chat_ids() and settings.get('telegram_notify', True) else None


def drain_notifications(path, settings, sender, summary, *, drops_only=False):
    """Claim before delivery; uncertain sends must never be automatically retried."""
    with closing(history.connect(path)) as db:
        rows = db.execute("SELECT * FROM tracking_events WHERE state='pending'").fetchall()
    if not rows:
        return
    target = _telegram_target(settings)
    for pending in rows:
        data = json.loads(pending['payload'])
        if drops_only and not telegram_format.is_drop(data):
            continue
        with closing(history.connect(path)) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT e.* FROM tracking_events e JOIN watched_products w ON w.product_key=e.product_key WHERE e.id=? AND e.state='pending' AND w.removed=0", (pending['id'],)).fetchone()
            if row is None:
                db.rollback()
                continue
            db.execute("UPDATE tracking_events SET state=? WHERE id=?", ('claimed' if target else 'skipped', row['id']))
            db.commit()
        if not target:
            continue
        try:
            # Serialize removal against delivery as in the original daily checker.
            with closing(history.connect(path)) as db:
                db.execute('BEGIN IMMEDIATE')
                if db.execute('SELECT 1 FROM watched_products WHERE product_key=? AND removed=0', (row['product_key'],)).fetchone():
                    sender(*target, telegram_format.price_message(data))
                    summary['notified'] += 1
                    db.execute("UPDATE tracking_events SET state='sent' WHERE id=?", (row['id'],))
                db.commit()
        except Exception:
            summary['errors'] += 1
            with closing(history.connect(path)) as db, db:
                db.execute("UPDATE tracking_events SET state='failed',error='Delivery failed or uncertain; not automatically resent' WHERE id=?", (row['id'],))


def _record_counts(db, day, error, event):
    for key in ('counts:' + day, 'digest_pending'):
        counts = _get(db, key, {})
        for name in ('checked', 'verified', 'unavailable', 'up', 'down'):
            counts.setdefault(name, 0)
        counts['checked'] += 1
        counts['unavailable' if error else 'verified'] += 1
        if event:
            counts[telegram_format.direction(event).lower()] += 1
            changes = counts.setdefault('changes', [])
            if len(changes) < 50:
                changes.append(event)
        _put(db, key, counts)


def _catalog_counts(callback):
    try:
        if callback is None:
            import site_catalog
            callback = site_catalog.stats
        result = callback()
        return result if isinstance(result, dict) else {}
    except Exception:
        return {}


def _daily_digest(path, settings, sender, summary, day, catalog_stats):
    if not settings.get('telegram_daily_summary', False):
        return
    target = _telegram_target(settings)
    if not target:
        return
    catalog = _catalog_counts(catalog_stats)
    key = 'digest:' + day
    with closing(history.connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        if _get(db, key):
            return
        counts = _get(db, 'digest_pending', {})
        _put(db, key, {'state': 'claimed'})
        _put(db, 'digest_pending', {})
        # Increases appear in this report; drops already received direct alerts.
        for row in db.execute("SELECT id,payload FROM tracking_events WHERE state='pending'").fetchall():
            if telegram_format.direction(json.loads(row['payload'])) == 'UP':
                db.execute("UPDATE tracking_events SET state='digest' WHERE id=?", (row['id'],))
    try:
        sender(*target, telegram_format.daily_message(day, counts, catalog))
        summary['digest_sent'] = True
        state = 'sent'
    except Exception:
        summary['errors'] += 1
        state = 'failed'
    with closing(history.connect(path)) as db, db:
        _put(db, key, {'state': state})


def run_daily(force=False, path=None, settings=None, now=None, fetcher=None, sender=None, progress=None, catalog_stats=None, *, mode='daily'):
    # Imports are lazy to keep the database layer independent from Tk startup.
    import wishlist_app as app
    from web_research import fetch_product_page, product_identity, normalize_product_url
    if mode not in {'daily', 'hourly', 'manual'}:
        raise ValueError('Tracking mode must be daily, hourly, or manual.')
    settings = dict(settings) if settings is not None else app.load_settings()
    app.wishlist_browser.set_enabled(bool(settings.get('browser_enabled', True)))
    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    day, stamp = now.date().isoformat(), now.astimezone(timezone.utc).isoformat()
    hour = now.astimezone(timezone.utc).strftime('%Y-%m-%dT%H')
    started = time.monotonic()
    owner = uuid.uuid4().hex
    summary = {'attempted': 0, 'changed': 0, 'errors': 0, 'notified': 0, 'skipped': False, 'status': ''}
    config = get_settings(path)
    with closing(history.connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        lease = _get(db, 'lease', {})
        reason = ''
        if lease and lease.get('until', '') > stamp:
            reason = 'A price check is already running.'
        elif not force and mode != 'manual' and not config['enabled']:
            reason = 'Daily price tracking is disabled.'
        elif not force and mode == 'daily' and now.strftime('%H:%M') < config['time']:
            reason = 'Waiting for the daily check time.'
        elif not force and mode == 'daily' and _get(db, 'last_day') == day:
            reason = 'Already checked today.'
        elif not force and mode == 'hourly' and _get(db, 'last_hourly_slot') == hour:
            reason = 'Already checked this hour.'
        if reason:
            db.rollback()
            report_progress(progress, reason, stage="history", completed=0, total=0, state="skipped")
            return {**summary, 'skipped': True, 'status': reason}
        _put(db, 'lease', {'owner': owner, 'until': (now.astimezone(timezone.utc) + timedelta(minutes=5)).isoformat()})
        db.commit()
    fetcher = fetcher or fetch_product_page
    sender = sender or notifications.send_message
    try:
        watches = [watch for watch in list_tracked(path=path) if force or mode != 'daily' or watch['last_check_day'] != day]
        watch_total = len(watches)
        report_progress(progress, f"Checking History prices · 0/{watch_total}", stage="history", completed=0, total=watch_total)
        for index, watch in enumerate(watches):
            report_progress(progress, f"Checking History prices · {index + 1}/{watch_total} · {watch['title'][:70]}",
                            stage="history", completed=index, total=watch_total)
            summary['attempted'] += 1
            page, error = {}, ''
            try:
                page = fetcher(watch['url'], watch['zipcode'] or str(settings.get('zipcode', '')))
                price = _money(page.get('price_value'))
                rejected = str(page.get('price_status') or '').lower() in {'rejected', 'ambiguous', 'unverified', 'unknown', 'unavailable'}
                if rejected or page.get('is_product') is False or not app._merchant_evidence(page) or app._evidence_currency(page) != 'USD' or not app._available(page) or price is None:
                    raise ValueError('Current listing price/stock could not be verified.')
                actual_url = str(page.get('url') or watch['url'])
                requested_id = product_identity(watch['url']) or normalize_product_url(watch['url'])
                actual_id = product_identity(actual_url) or normalize_product_url(actual_url)
                if requested_id != actual_id:
                    raise ValueError('Listing identity changed; previous price retained.')
                old_identity = json.loads(watch['identity_json'])
                if old_identity.get('identifiers') and not app._exact_product_match(old_identity, page):
                    raise ValueError('Product identity or variant changed; previous price retained.')
                tax = watch['tax_rate']
                subtotal = price * watch['quantity']
                estimate = app.delivered_estimate(watch['url'], subtotal, tax)
                if watch['shipping'] is not None:
                    estimate['delivered_total'] = round(subtotal * (1 + tax / 100) + float(watch['shipping']), 2)
                total = _money(estimate['delivered_total'])
                if total is None:
                    raise ValueError('Delivered estimate is unavailable.')
            except Exception as exc:
                error = str(exc)[:240]
                summary['errors'] += 1
            with closing(history.connect(path)) as db:
                db.execute('BEGIN IMMEDIATE')
                if _get(db, 'lease', {}).get('owner') != owner:
                    db.rollback()
                    summary['state'] = 'error'
                    summary['status'] = 'Check ownership expired; retry safely.'
                    report_progress(progress, summary['status'], stage="history", state="error")
                    return summary
                _put(db, 'lease', {'owner': owner, 'until': (now.astimezone(timezone.utc) + timedelta(seconds=time.monotonic()-started, minutes=5)).isoformat()})
                current = db.execute('SELECT * FROM watched_products WHERE product_key=? AND removed=0 AND revision=?', (watch['key'], watch['revision'])).fetchone()
                if current is None:
                    db.commit()
                    report_progress(progress, f"History prices checked · {index + 1}/{watch_total} (product removed)",
                                    stage="history", completed=index + 1, total=watch_total)
                    continue
                db.execute('UPDATE watched_products SET last_attempt=?,last_check_day=?,status=? WHERE product_key=?',
                           (stamp, day if mode == 'daily' else current['last_check_day'], error or 'Verified original listing; delivered total is an estimate.', watch['key']))
                event = None
                if not error:
                    prior_price, prior_total = watch['baseline_price'], watch['baseline_total']
                    changed = prior_price is not None and (abs(price-prior_price) >= .005 or (prior_total is not None and abs(total-prior_total) >= .005))
                    identity = {k: page[k] for k in ('identifiers', 'variants', 'brand', 'title') if k in page}
                    db.execute('UPDATE watched_products SET baseline_price=?,baseline_total=?,currency=?,identity_json=?,last_seen=?,observations=observations+1,change=? WHERE product_key=?',
                               (price,total,'USD',json.dumps(identity),stamp,round(total-prior_total,2) if prior_total is not None else None,watch['key']))
                    run_id = 'tracking-' + owner
                    db.execute('INSERT OR IGNORE INTO runs(id,captured_at,provider,source_name) VALUES(?,?,?,?)',(run_id,stamp,mode.title() + ' original-listing check','History watchlist'))
                    db.execute('INSERT OR IGNORE INTO points(run_id,captured_at,product_key,url,title,section,kind,vendor,item_price,delivered_total,currency) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                               (run_id,stamp,watch['key'],watch['url'],watch['title'],watch['section'],'original','',price,total,'USD'))
                    if changed:
                        event = {'title': watch['title'], 'url': watch['url'], 'old_price': prior_price, 'price': price,
                                 'old_total': prior_total, 'total': total, 'quantity': watch['quantity'],
                                 'verified_at': (now.astimezone(timezone.utc) + timedelta(seconds=time.monotonic()-started)).isoformat(),
                                 'stock': str(page.get('availability') or 'verified available')}
                        if settings.get('telegram_notify', True):
                            db.execute('INSERT INTO tracking_events(id,product_key,payload) VALUES(?,?,?)',(uuid.uuid4().hex,watch['key'],json.dumps(event)))
                        summary['changed'] += 1
                _record_counts(db, day, error, event)
                db.commit()
            drain_notifications(path, settings, sender, summary, drops_only=True)
            report_progress(progress, f"History prices checked · {index + 1}/{watch_total} · {summary['errors']} unavailable",
                            stage="history", completed=index + 1, total=watch_total)
        report_progress(progress, "Finishing price checks and Telegram updates…", stage="notifications")
        drain_notifications(path, settings, sender, summary,
                            drops_only=bool(settings.get('telegram_daily_summary', False)))
        if mode == 'daily':
            _daily_digest(path, settings, sender, summary, day, catalog_stats)
        summary['status'] = f"Checked {summary['attempted']}; {summary['changed']} changed; {summary['notified']} Telegram alerts; {summary['errors']} errors."
        if summary.get('digest_sent'):
            summary['status'] += ' Daily report sent.'
        with closing(history.connect(path)) as db:
            if mode == 'daily':
                _put(db, 'last_day', day)
            elif mode == 'hourly':
                _put(db, 'last_hourly_slot', hour)
            _put(db, 'last_summary', summary)
            db.commit()
        report_progress(progress, summary['status'], stage="history", completed=watch_total, total=watch_total, state="complete")
        return summary
    finally:
        with closing(history.connect(path)) as db:
            if _get(db, 'lease', {}).get('owner') == owner:
                db.execute("DELETE FROM tracking_state WHERE key='lease'")
                db.commit()
