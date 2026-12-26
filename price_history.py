"""Local price history for Wishlist Researcher.

Every research run stores one observation per product (and per verified option)
in a small SQLite file beside the app settings.  The History tab reads it back to
draw a delivered-total chart, so a wishlist becomes a watchlist over time.

Points are keyed by retailer product identity (ASIN, TCIN, Walmart item id, ...)
so a tracked product survives URL changes and campaign parameters.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

DB_FILENAME = "history.db"
RETENTION_DAYS = 730
MAX_SERIES_ROWS = 50_000

KIND_ORIGINAL = "original"
KIND_SAME = "same"
KIND_ALTERNATIVE = "alternative"
KIND_SIMILAR = "similar"

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    captured_at TEXT NOT NULL,
    provider TEXT,
    source_name TEXT,
    product_count INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS points (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    product_key TEXT NOT NULL,
    url TEXT,
    title TEXT,
    section TEXT,
    kind TEXT NOT NULL,
    vendor TEXT,
    item_price REAL,
    delivered_total REAL,
    currency TEXT DEFAULT 'USD'
);
CREATE INDEX IF NOT EXISTS idx_points_key ON points(product_key, captured_at);
CREATE INDEX IF NOT EXISTS idx_points_run ON points(run_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_points_once
    ON points(run_id, product_key, kind, vendor);
"""


def default_db_path() -> Path:
    explicit = (os.environ.get("WISHLIST_HISTORY_DB") or "").strip()
    if explicit:
        return Path(explicit)
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "WishlistResearcher" / DB_FILENAME


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def connect(path: Path | None = None) -> sqlite3.Connection:
    target = Path(path) if path else default_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(target), timeout=15)
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    import price_tracking
    price_tracking.ensure_schema(connection)
    return connection


def _clean(value: object) -> str:
    return " ".join(str(value or "").split()).strip()


def record_run(
    points: list[dict],
    *,
    provider: str = "",
    source_name: str = "",
    run_id: str | None = None,
    path: Path | None = None,
) -> dict:
    """Insert one run and its observations.  Returns a small summary dict.

    History contains only wishlist (original) products. Alternate/similar rows
    are intentionally dropped here; they are published to the cumulative
    wishlist alternatives note instead.
    """
    usable = [point for point in points
              if point.get("product_key") and (point.get("kind") or KIND_ORIGINAL) == KIND_ORIGINAL]
    if not usable:
        return {"run_id": "", "points": 0, "products": 0}
    run_id = run_id or uuid.uuid4().hex
    captured = _now()
    products = {str(point["product_key"]) for point in usable}
    with _lock, closing(connect(path)) as connection:
        connection.execute(
            "INSERT OR REPLACE INTO runs (id, captured_at, provider, source_name, product_count) "
            "VALUES (?, ?, ?, ?, ?)",
            (run_id, captured, _clean(provider), _clean(source_name), len(products)),
        )
        inserted = 0
        for point in usable:
            import price_tracking
            price_tracking.enroll(connection, point)
            delivered = _number(point.get("delivered_total"))
            item_price = _number(point.get("item_price"))
            cursor = connection.execute(
                "INSERT OR IGNORE INTO points (run_id, captured_at, product_key, url, title, "
                "section, kind, vendor, item_price, delivered_total, currency) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    captured,
                    _clean(point.get("product_key")),
                    _clean(point.get("url")),
                    _clean(point.get("title"))[:400],
                    _clean(point.get("section"))[:200],
                    _clean(point.get("kind")) or KIND_ORIGINAL,
                    _clean(point.get("vendor"))[:120],
                    item_price,
                    delivered,
                    _clean(point.get("currency")) or "USD",
                ),
            )
            inserted += cursor.rowcount or 0
        connection.commit()
    prune(path=path)
    return {"run_id": run_id, "points": inserted, "products": len(products)}


def _number(value: object) -> float | None:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _rows(path: Path | None = None) -> list[sqlite3.Row]:
    target = Path(path) if path else default_db_path()
    if not target.exists():
        return []
    with _lock, closing(connect(path)) as connection:
        return list(
            connection.execute(
                "SELECT product_key, captured_at, title, section, kind, vendor, "
                "item_price, delivered_total FROM points "
                "ORDER BY captured_at ASC, id ASC LIMIT ?",
                (MAX_SERIES_ROWS,),
            )
        )


def _grouped(rows: list[sqlite3.Row]) -> dict[str, dict[str, dict]]:
    """Group rows as {product: {captured_at: {kind: (total, item, title, vendor)}}}."""
    grouped: dict[str, dict[str, dict]] = {}
    for row in rows:
        key = str(row["product_key"])
        stamp = str(row["captured_at"])
        kind = str(row["kind"] or KIND_ORIGINAL)
        total = row["delivered_total"]
        if total is None:
            continue
        bucket = grouped.setdefault(key, {}).setdefault(stamp, {})
        previous = bucket.get(kind)
        if previous is None or float(total) < previous[0]:
            bucket[kind] = (
                float(total),
                float(row["item_price"] or 0),
                str(row["title"] or ""),
                str(row["vendor"] or ""),
            )
    return grouped


def products(path: Path | None = None) -> list[dict]:
    """One row per tracked product with its latest and previous delivered total."""
    rows = _rows(path)
    grouped = _grouped(rows)
    sections: dict[str, str] = {}
    for row in rows:
        if row["section"]:
            sections[str(row["product_key"])] = str(row["section"])
    output: list[dict] = []
    for key, by_stamp in grouped.items():
        stamps = sorted(by_stamp)
        if not stamps:
            continue
        latest = by_stamp[stamps[-1]]
        previous_total = None
        for stamp in reversed(stamps[:-1]):
            values = by_stamp[stamp]
            previous_total = values.get(KIND_ORIGINAL, next(iter(values.values())))[0]
            break
        original = latest.get(KIND_ORIGINAL)
        cheapest = min(value[0] for value in latest.values())
        title = (original[2] if original else "") or next(
            (value[2] for value in latest.values() if value[2]), key
        )
        change = None
        if previous_total is not None and original is not None:
            change = round(original[0] - previous_total, 2)
        output.append(
            {
                "key": key,
                "title": title,
                "section": sections.get(key, ""),
                "latest_total": round(original[0], 2) if original else round(cheapest, 2),
                "cheapest_total": round(cheapest, 2),
                "previous_total": round(previous_total, 2) if previous_total is not None else None,
                "change": change,
                "observations": len(stamps),
                "last_seen": stamps[-1],
            }
        )
    output.sort(key=lambda item: (item["section"].lower(), item["title"].lower()))
    return output


def series(product_key: str, path: Path | None = None) -> list[dict]:
    """Return one entry per run: original total plus the cheapest option totals."""
    grouped = _grouped(_rows(path))
    by_stamp = grouped.get(str(product_key), {})
    output: list[dict] = []
    for stamp in sorted(by_stamp):
        values = by_stamp[stamp]
        original = values.get(KIND_ORIGINAL)
        total = original[0] if original else min(value[0] for value in values.values())
        output.append(
            {
                "captured_at": stamp,
                "total": round(total, 2),
                "item_price": round(original[1], 2) if original else None,
                "same": round(values[KIND_SAME][0], 2) if KIND_SAME in values else None,
                "alternative": round(values[KIND_ALTERNATIVE][0], 2)
                if KIND_ALTERNATIVE in values
                else None,
            }
        )
    return output


def stats(path: Path | None = None) -> dict:
    target = Path(path) if path else default_db_path()
    if not target.exists():
        return {"path": str(target), "runs": 0, "points": 0, "products": 0}
    with _lock, closing(connect(path)) as connection:
        runs = connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        points = connection.execute("SELECT COUNT(*) FROM points").fetchone()[0]
        tracked = connection.execute("SELECT COUNT(DISTINCT product_key) FROM points").fetchone()[0]
    return {"path": str(target), "runs": runs, "points": points, "products": tracked}


def prune(days: int = RETENTION_DAYS, path: Path | None = None) -> int:
    if days <= 0:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).replace(microsecond=0).isoformat()
    with _lock, closing(connect(path)) as connection:
        removed = connection.execute("DELETE FROM points WHERE captured_at < ?", (cutoff,)).rowcount
        connection.execute("DELETE FROM runs WHERE id NOT IN (SELECT DISTINCT run_id FROM points)")
        connection.commit()
    return max(0, removed or 0)


def clear(path: Path | None = None) -> None:
    """Remove every tracked product and its saved observations/alerts."""
    with _lock, closing(connect(path)) as connection:
        connection.execute("DELETE FROM points")
        connection.execute("DELETE FROM runs")
        connection.execute("UPDATE watched_products SET removed=1,revision=revision+1")
        connection.execute("DELETE FROM tracking_events")
        connection.execute("DELETE FROM tracking_state WHERE key LIKE 'best_offer:%' OR key='alternative_urls'")
        connection.execute("DELETE FROM source_check_progress")
        connection.commit()
