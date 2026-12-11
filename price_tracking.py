"""Persistent daily original-listing checks. No model calls or discovery searches."""
from __future__ import annotations

import hashlib
import json
import math
import sys
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import notifications
import price_history as history
import scheduler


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
    """)
    # One migration only; never reconstruct removed products from old observations.
    if db.execute("SELECT 1 FROM tracking_state WHERE key='migrated'").fetchone():
        return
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
    if point.get('kind', 'original') not in {'original', 'similar'} or not point.get('url'):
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


def run_daily(force=False, path=None, settings=None, now=None, fetcher=None, sender=None):
    # Imports are lazy to keep the database layer independent from Tk startup.
    import wishlist_app as app
    from web_research import fetch_product_page, product_identity, normalize_product_url
    settings = dict(settings) if settings is not None else app.load_settings()
    app.wishlist_browser.set_enabled(bool(settings.get('browser_enabled', True)))
    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    day, stamp = now.date().isoformat(), now.astimezone(timezone.utc).isoformat()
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
        elif not force and not config['enabled']:
            reason = 'Daily price tracking is disabled.'
        elif not force and now.strftime('%H:%M') < config['time']:
            reason = 'Waiting for the daily check time.'
        elif not force and _get(db, 'last_day') == day:
            reason = 'Already checked today.'
        if reason:
            db.rollback()
            return {**summary, 'skipped': True, 'status': reason}
        _put(db, 'lease', {'owner': owner, 'until': (now.astimezone(timezone.utc) + timedelta(minutes=5)).isoformat()})
        db.commit()
    fetcher = fetcher or fetch_product_page
    sender = sender or notifications.send_message
    try:
        for watch in list_tracked(path=path):
            if not force and watch['last_check_day'] == day:
                continue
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
                    summary['status'] = 'Check ownership expired; retry safely.'
                    return summary
                _put(db, 'lease', {'owner': owner, 'until': (now.astimezone(timezone.utc) + timedelta(seconds=time.monotonic()-started, minutes=5)).isoformat()})
                current = db.execute('SELECT * FROM watched_products WHERE product_key=? AND removed=0 AND revision=?', (watch['key'], watch['revision'])).fetchone()
                if current is None:
                    db.commit()
                    continue
                db.execute('UPDATE watched_products SET last_attempt=?,last_check_day=?,status=? WHERE product_key=?',
                           (stamp, day, error or 'Verified original listing; delivered total is an estimate.', watch['key']))
                if not error:
                    prior_price, prior_total = watch['baseline_price'], watch['baseline_total']
                    changed = prior_price is not None and (abs(price-prior_price) >= .005 or (prior_total is not None and abs(total-prior_total) >= .005))
                    identity = {k: page[k] for k in ('identifiers', 'variants', 'brand', 'title') if k in page}
                    db.execute('UPDATE watched_products SET baseline_price=?,baseline_total=?,currency=?,identity_json=?,last_seen=?,observations=observations+1,change=? WHERE product_key=?',
                               (price,total,'USD',json.dumps(identity),stamp,round(total-prior_total,2) if prior_total is not None else None,watch['key']))
                    run_id = 'tracking-' + owner
                    db.execute('INSERT OR IGNORE INTO runs(id,captured_at,provider,source_name) VALUES(?,?,?,?)',(run_id,stamp,'Daily original-listing check','History watchlist'))
                    db.execute('INSERT OR IGNORE INTO points(run_id,captured_at,product_key,url,title,section,kind,vendor,item_price,delivered_total,currency) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                               (run_id,stamp,watch['key'],watch['url'],watch['title'],watch['section'],'original','',price,total,'USD'))
                    if changed:
                        event = {'title': watch['title'], 'url': watch['url'], 'old_price': prior_price, 'price': price,
                                 'old_total': prior_total, 'total': total, 'quantity': watch['quantity']}
                        if settings.get('telegram_notify', True):
                            db.execute('INSERT INTO tracking_events(id,product_key,payload) VALUES(?,?,?)',(uuid.uuid4().hex,watch['key'],json.dumps(event)))
                        summary['changed'] += 1
                db.commit()
        # Claim before sending: at most once across crashes/restarts. Unknown delivery
        # after a transport timeout remains visible rather than risking duplicates.
        token = notifications.load_secret('telegram-bot-token')
        chat = str(settings.get('telegram_chat_id') or '').strip()
        if token and chat and chat in notifications.allowed_chat_ids() and settings.get('telegram_notify', True):
            with closing(history.connect(path)) as db:
                ids = [r[0] for r in db.execute("SELECT id FROM tracking_events WHERE state='pending'")]
            for event_id in ids:
                with closing(history.connect(path)) as db:
                    db.execute('BEGIN IMMEDIATE')
                    row = db.execute("SELECT e.* FROM tracking_events e JOIN watched_products w ON w.product_key=e.product_key WHERE e.id=? AND e.state='pending' AND w.removed=0", (event_id,)).fetchone()
                    if row is None:
                        db.rollback()
                        continue
                    db.execute("UPDATE tracking_events SET state='claimed' WHERE id=?", (event_id,))
                    db.commit()
                data = json.loads(row['payload'])
                delta = data['price'] - data['old_price']
                direction = 'UP' if delta > 0 else 'DOWN' if delta < 0 else ('UP' if data['total'] > data['old_total'] else 'DOWN')
                message = (f"Price {direction}: {data['title']}\nVerified item: ${data['old_price']:,.2f} -> ${data['price']:,.2f}\n"
                           f"Delivered estimate ({data['quantity']} unit(s)): ${data['old_total']:,.2f} -> ${data['total']:,.2f}\n{data['url']}")
                try:
                    # Hold a short write transaction during send to serialize removal.
                    with closing(history.connect(path)) as db:
                        db.execute('BEGIN IMMEDIATE')
                        active = db.execute('SELECT 1 FROM watched_products WHERE product_key=? AND removed=0',(row['product_key'],)).fetchone()
                        if active:
                            sender(token, chat, message)
                            summary['notified'] += 1
                            db.execute("UPDATE tracking_events SET state='sent' WHERE id=?",(event_id,))
                        db.commit()
                except Exception:
                    summary['errors'] += 1
                    with closing(history.connect(path)) as db:
                        db.execute("UPDATE tracking_events SET state='failed',error='Delivery failed or uncertain; not automatically resent' WHERE id=?",(event_id,))
                        db.commit()
        else:
            with closing(history.connect(path)) as db:
                db.execute("UPDATE tracking_events SET state='skipped',error='Telegram disabled or not configured' WHERE state='pending'")
                db.commit()
        summary['status'] = f"Checked {summary['attempted']}; {summary['changed']} changed; {summary['notified']} Telegram alerts; {summary['errors']} errors."
        with closing(history.connect(path)) as db:
            _put(db, 'last_day', day)
            _put(db, 'last_summary', summary)
            db.commit()
        return summary
    finally:
        with closing(history.connect(path)) as db:
            if _get(db, 'lease', {}).get('owner') == owner:
                db.execute("DELETE FROM tracking_state WHERE key='lease'")
                db.commit()
