"""Plain-text tracking alerts; no network access or secret handling."""
import math


def _delta(data, old_key, new_key):
    try:
        old, new = float(data[old_key]), float(data[new_key])
        return new - old if math.isfinite(old) and math.isfinite(new) and old > 0 and new >= 0 else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def is_drop(data):
    """Either verified comparison can qualify, including opposite movements."""
    return any(change is not None and change < 0
               for change in (_delta(data, 'old_price', 'price'), _delta(data, 'old_total', 'total')))


def _mixed_note(data):
    item, total = _delta(data, 'old_price', 'price'), _delta(data, 'old_total', 'total')
    if item is not None and total is not None and item * total < 0:
        return f"mixed change: item {'UP' if item > 0 else 'DOWN'}, delivered {'UP' if total > 0 else 'DOWN'}"
    return ''


def direction(data):
    delta = data['price'] - data['old_price']
    if not delta:
        delta = (data.get('total') or 0) - (data.get('old_total') or 0)
    return 'UP' if delta > 0 else 'DOWN'


def _amount(value):
    return f'${value:,.2f}' if value is not None else 'unavailable'


def _percent(old, new):
    return f' ({(new / old - 1) * 100:+.2f}%)' if old and new is not None else ''


def _change(old, new):
    if old is None or new is None:
        return 'unavailable'
    amount = new - old
    return ('-' if amount < 0 else '+') + _amount(abs(amount)) + _percent(old, new)


def price_message(data):
    mixed = _mixed_note(data)
    heading = f'Price drop ({mixed})' if mixed else f'Price {direction(data)}'
    return (f"{heading}: {str(data['title'])[:180]}\n"
            f"Original price: {_amount(data['old_price'])}\n"
            f"New price: {_amount(data['price'])}\n"
            f"Price change: {_change(data['old_price'], data['price'])}\n\n"
            f"Delivered estimate ({data['quantity']} unit(s))\n"
            f"Original delivered total: {_amount(data.get('old_total'))}\n"
            f"New delivered total: {_amount(data.get('total'))}\n"
            f"Delivered change: {_change(data.get('old_total'), data.get('total'))}\n\n"
            f"Original = previous verified price.\n"
            f"Verified: {data.get('verified_at', 'timestamp unavailable')}\n"
            f"Stock: {str(data.get('stock') or 'verified available')[:80]}\n{data['url']}")


def daily_message(day, counts, catalog):
    catalog = catalog or {}
    def count(*keys):
        for key in keys:
            if key in catalog:
                try:
                    return max(0, int(catalog[key]))
                except (TypeError, ValueError, OverflowError):
                    pass
        return 'unavailable'
    additions = (f"added in 24h: {count('new_24h')}" if 'new_24h' in catalog
                 else f"new today: {count('new_today', 'new_sites', 'new')}")
    message = (f"Wishlist daily report · {day} · since previous report\n"
            f"Shopping sites: {count('total', 'sites_total', 'total_sites')}; {additions}\n"
            f"Price checks: {counts.get('checked', 0)}; verified: {counts.get('verified', 0)}; "
            f"unavailable: {counts.get('unavailable', 0)}\n"
            f"Price changes: {counts.get('up', 0)} up; {counts.get('down', 0)} down")
    shown = 0
    for data in counts.get('changes', []):
        mixed = _mixed_note(data)
        label = direction(data) + (f' ({mixed})' if mixed else '')
        detail = (f"\n\n{label}: {str(data['title'])[:120]}\n"
                  f"Original price: {_amount(data['old_price'])}\n"
                  f"New price: {_amount(data['price'])}\n"
                  f"Original delivered total: {_amount(data.get('old_total'))}\n"
                  f"New delivered total: {_amount(data.get('total'))}\n"
                  f"Quantity: {data['quantity']} unit(s); delivered totals are estimates.\n{data['url']}")
        if len((message + detail).encode('utf-16-le')) // 2 > 3500:
            continue
        message += detail
        shown += 1
    omitted = counts.get('up', 0) + counts.get('down', 0) - shown
    if omitted > 0:
        message += f'\n\nAnd {omitted} more price change(s) in History.'
    return message


def source_price_message(data):
    """Telegram alert for a better price found at a newly discovered source."""
    old_total, new_total = data.get('old_total'), data.get('new_total')
    try:
        amount = float(old_total) - float(new_total)
        percent = float(new_total) / float(old_total) - 1
        savings = f'Savings: ${amount:,.2f} ({percent * 100:+.2f}%) delivered' if amount > 0 else ''
    except (TypeError, ValueError, ZeroDivisionError):
        savings = ''
    quantity = data.get('quantity') or 1
    weight = ' each' if quantity > 1 else ''
    try:
        price_text = f"${float(data.get('price')):,.2f}{weight}"
    except (TypeError, ValueError):
        price_text = 'unavailable'
    lines = [
        f"Better price found at a new library source: {str(data.get('product') or 'Tracked product')[:160]}",
        f"New source: {data.get('source_host')}",
        f"Price at source: {price_text} -> {_amount(new_total)} delivered",
        f"Previous best: {_amount(old_total)} delivered",
    ]
    if savings:
        lines.append(savings)
    lines.extend([
        f"Match: {data.get('match') or 'verified product match'}",
        f"Checked: {data.get('checked_at', 'timestamp unavailable')}",
        f"{data.get('offer_url')}",
        'Added to History as a tracked offer.',
    ])
    return '\n'.join(lines)
