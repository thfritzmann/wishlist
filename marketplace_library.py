"""Retailer and marketplace routing built from ``online_marketplace_library.md``.

The library is a curated directory of marketplaces, resale services, comparison
sites and direct retailers.  This module turns it into routing data for the
alternative-product search:

* pick a small, relevant batch of sources for a product (instead of guessing
  retailers from a search engine only),
* generate ``site:`` searches against those sources,
* recognise which hosts are already known so results can be ranked,
* give the AI provider a compact summary of the routing rules and the cost
  normalisation formula.

If the library file is missing the module degrades gracefully: a built-in
fallback list of large general marketplaces is used instead.
"""

from __future__ import annotations

import os
import re
import threading
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

LIBRARY_FILENAME = "online_marketplace_library.md"

# Used only when the library file cannot be found.
FALLBACK_SOURCES: tuple[tuple[str, str, str, str], ...] = (
    ("ebay", "https://www.ebay.com/", "marketplace", "general goods; electronics; home"),
    ("amazon-warehouse", "https://www.amazon.com/", "hybrid", "general goods; electronics; home; books"),
    ("walmart", "https://www.walmart.com/", "hybrid", "general goods; electronics; home"),
    ("target", "https://www.target.com/", "retailer", "general goods; home; personal care"),
    ("best-buy", "https://www.bestbuy.com/", "retailer", "electronics; appliances"),
    ("bh-photo", "https://www.bhphotovideo.com/", "retailer", "electronics; cameras; audio"),
    ("back-market", "https://www.backmarket.com/", "managed_resale", "electronics; phones; computers"),
    ("swappa", "https://swappa.com/", "managed_resale", "electronics; phones; computers"),
    ("etsy", "https://www.etsy.com/", "marketplace", "handmade; home; fashion; collectibles"),
    ("google-shopping", "https://shopping.google.com/", "comparison", "general"),
)

_ROW_RE = re.compile(r"^\|\s*(src-[a-z0-9-]+)\s*\|(.+)\|\s*$")
_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_EVIDENCE_RE = re.compile(r"^\s*\[(PAGE|SEARCH|CANDIDATE)\]")

# Source types worth trying first for a "same product, cheaper" search.
_CONDITION_TYPES = {
    "new": ("hybrid", "retailer", "marketplace", "comparison"),
    "used": ("managed_resale", "marketplace", "classified", "auction", "hybrid"),
    "any": ("hybrid", "marketplace", "managed_resale", "retailer", "comparison"),
}

_TYPE_WEIGHT = {
    "hybrid": 5.0,
    "marketplace": 4.5,
    "managed_resale": 4.0,
    "retailer": 3.0,
    "comparison": 3.5,
    "classified": 2.0,
    "auction": 1.5,
    "deals": 1.0,
    "b2b": 0.5,
}

CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "electronics": ("earbud", "headphone", "speaker", "camera", "lens", "monitor", "keyboard", "mouse",
                    "laptop", "tablet", "phone", "charger", "cable", "ssd", "drive", "router", "tv",
                    "console", "gpu", "cpu", "microphone", "webcam", "watch", "fitness tracker"),
    "computers": ("laptop", "desktop", "ssd", "ram", "gpu", "cpu", "monitor", "keyboard", "mouse", "printer"),
    "home": ("lamp", "chair", "table", "desk", "shelf", "mattress", "pillow", "towel", "curtain", "rug",
             "vase", "storage", "kitchen", "cookware", "vacuum", "fan", "heater", "blanket"),
    "appliances": ("vacuum", "blender", "mixer", "toaster", "microwave", "refrigerator", "washer", "dryer",
                   "air fryer", "coffee maker", "kettle", "dishwasher"),
    "fashion": ("shirt", "dress", "jeans", "jacket", "shoe", "sneaker", "boot", "bag", "wallet", "belt",
                "coat", "sweater", "sock", "hat"),
    "beauty": ("shampoo", "conditioner", "lotion", "cleanser", "moisturizer", "serum", "lipstick",
               "deodorant", "perfume", "sunscreen"),
    "personal care": ("toothpaste", "toothbrush", "floss", "mouthwash", "deodorant", "razor", "soap",
                      "body wash", "shampoo", "conditioner"),
    "books": ("book", "novel", "paperback", "hardcover", "isbn", "textbook", "comic", "manga"),
    "sport": ("bike", "bicycle", "tent", "backpack", "kayak", "ski", "snowboard", "dumbbell", "yoga",
              "running", "hiking", "golf", "fishing"),
    "tools": ("drill", "saw", "wrench", "screwdriver", "toolbox", "hammer", "sander", "ladder"),
    "toys": ("lego", "puzzle", "doll", "figure", "board game", "playset", "plush"),
    "collectibles": ("card", "trading card", "funko", "memorabilia", "autograph", "sticker"),
    "audio": ("headphone", "earbud", "speaker", "amplifier", "turntable", "microphone", "synthesizer",
              "guitar", "piano", "drum"),
    "cameras": ("camera", "lens", "tripod", "flash", "gimbal", "mirrorless", "dslr"),
    "baby": ("stroller", "car seat", "crib", "diaper", "bottle", "high chair", "baby monitor"),
    "grocery": ("coffee", "tea", "snack", "protein", "supplement", "vitamin", "food"),
}


@dataclass
class Source:
    source_id: str
    name: str
    url: str
    host: str
    type: str
    markets: str
    categories: str
    condition: str
    notes: str
    evidence: str = ""
    section: str = ""
    category_tokens: frozenset[str] = field(default_factory=frozenset)

    def as_dict(self) -> dict[str, str]:
        return {
            "id": self.source_id,
            "name": self.name,
            "url": self.url,
            "host": self.host,
            "type": self.type,
            "markets": self.markets,
            "categories": self.categories,
            "condition": self.condition,
            "notes": self.notes,
        }


_LOCK = threading.Lock()
_CACHE: dict[str, object] = {"signature": None, "sources": (), "text": ""}
_DISCOVERED_CACHE: dict[str, object] = {"token": None, "sources": ()}


def library_path() -> Path:
    explicit = (os.environ.get("WISHLIST_MARKETPLACE_LIBRARY") or "").strip()
    if explicit:
        return Path(explicit)
    return Path(__file__).resolve().parent / LIBRARY_FILENAME


def _host_of(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _clean(value: str) -> str:
    return " ".join(value.replace("`", "").split()).strip()


def _parse(text: str) -> list[Source]:
    sources: list[Source] = []
    section = ""
    for line in text.splitlines():
        heading = re.match(r"^#{2,3}\s+(.+?)\s*$", line)
        if heading:
            section = heading.group(1).strip()
            continue
        match = _ROW_RE.match(line)
        if not match:
            continue
        cells = [cell.strip() for cell in match.group(2).split("|")]
        if len(cells) < 6:
            continue
        source_cell, type_cell, markets_cell, categories_cell, condition_cell = cells[:5]
        notes_cell = cells[5]
        evidence_cell = cells[6] if len(cells) > 6 else ""
        link = _LINK_RE.search(source_cell)
        if not link:
            continue
        name, url = link.group(1).strip(), link.group(2).strip()
        evidence_match = _EVIDENCE_RE.match(evidence_cell)
        evidence = evidence_match.group(1) if evidence_match else ""
        categories = _clean(categories_cell)
        tokens = {
            token
            for token in re.findall(r"[a-z0-9]+", categories.lower().replace(";", " "))
            if len(token) > 2
        }
        sources.append(
            Source(
                source_id=match.group(1),
                name=name or _host_of(url),
                url=url,
                host=_host_of(url),
                type=_clean(type_cell).lower(),
                markets=_clean(markets_cell),
                categories=categories,
                condition=_clean(condition_cell).lower(),
                notes=_clean(notes_cell),
                evidence=evidence,
                section=section,
                category_tokens=frozenset(tokens),
            )
        )
    return sources


def _fallback_sources() -> list[Source]:
    return [
        Source(
            source_id=f"fallback-{slug}",
            name=slug.replace("-", " ").title(),
            url=url,
            host=_host_of(url),
            type=kind,
            markets="US",
            categories="general goods; " + categories,
            condition="mixed",
            notes="Built-in fallback source.",
            category_tokens=frozenset(re.findall(r"[a-z0-9]+", categories)),
        )
        for slug, url, kind, categories in FALLBACK_SOURCES
    ]


def _discovered_sources(force: bool = False) -> tuple[Source, ...]:
    """Read screened sources, caching them only when the catalog exposes a signature."""
    try:
        import site_catalog
    except Exception:
        return ()
    token_function = getattr(site_catalog, 'sources_cache_token', None)
    if callable(token_function):
        try:
            token = token_function()
        except Exception:
            token = None
        if token is not None:
            if not force:
                with _LOCK:
                    if _DISCOVERED_CACHE['token'] == token:
                        return _DISCOVERED_CACHE['sources']
            try:
                discovered = tuple(site_catalog.sources())
            except Exception:
                discovered = ()
            with _LOCK:
                _DISCOVERED_CACHE.update(token=token, sources=discovered)
            return discovered
    try:
        return tuple(site_catalog.sources())
    except Exception:
        return ()


def _merge_discovered(curated: list[Source], force: bool = False) -> list[Source]:
    """Merge optional, read-only discovery outside the curated cache and lock."""
    discovered = list(_discovered_sources(force=force))
    merged: list[Source] = []
    seen: set[str] = set()
    for source in [*curated, *discovered]:
        if not isinstance(source, Source) or not isinstance(source.host, str):
            continue
        host = source.host.strip().lower().rstrip('.')
        if host.startswith('www.'):
            host = host[4:]
        try:
            host = host.encode('idna').decode('ascii')
        except UnicodeError:
            continue
        if host and host not in seen:
            seen.add(host)
            merged.append(source)
    return merged


def load(force: bool = False) -> list[Source]:
    """Return curated plus current discovered hosts, preferring curated records."""
    path = library_path()
    try:
        stat = path.stat()
        signature = (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        signature = (str(path), 0, 0)
    with _LOCK:
        cached = list(_CACHE["sources"]) if not force and _CACHE["signature"] == signature and _CACHE["sources"] else None
    if cached is not None:
        return _merge_discovered(cached, force=force)
    sources: list[Source] = []
    text = ""
    if signature[1]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            sources = _parse(text)
        except OSError:
            sources = []
    if not sources:
        sources = _fallback_sources()
        text = ""
    with _LOCK:
        _CACHE.update({"signature": signature, "sources": tuple(sources), "text": text})
    return _merge_discovered(sources, force=force)


def stats() -> dict[str, object]:
    sources = load()
    by_type: dict[str, int] = {}
    for source in sources:
        by_type[source.type] = by_type.get(source.type, 0) + 1
    return {
        "path": str(library_path()),
        "found": bool(_CACHE.get("text")),
        "total": len(sources),
        "by_type": by_type,
    }


def _host_index() -> dict[str, Source]:
    index: dict[str, Source] = {}
    for source in load():
        index.setdefault(source.host, source)
    return index


def record_for_host(host: str) -> Source | None:
    host = (host or "").lower()
    if host.startswith("www."):
        host = host[4:]
    index = _host_index()
    if host in index:
        return index[host]
    # Match parent domains, e.g. uk.ebay.com -> ebay.com
    parts = host.split(".")
    for index_at in range(1, len(parts) - 1):
        candidate = ".".join(parts[index_at:])
        if candidate in index:
            return index[candidate]
    return None


def is_known_source(url: str) -> bool:
    return record_for_host(_host_of(url)) is not None


def infer_categories(text: str) -> set[str]:
    """Guess catalogue categories from a product title."""
    lowered = f" {text.lower()} "
    found: set[str] = set()
    for category, keywords in CATEGORY_KEYWORDS.items():
        if any(f" {keyword}" in lowered for keyword in keywords):
            found.add(category)
    return found


def _market_weight(source: Source) -> float:
    markets = source.markets.lower()
    if "united states" in markets or re.search(r"\bus\b", markets):
        return 3.0
    if "international" in markets:
        return 1.5
    if "worldwide" in markets or "global" in markets:
        return 1.0
    return 0.0


def _is_domestic(source: Source) -> bool:
    markets = source.markets.lower().replace(';', ' ').replace(',', ' ')
    words = set(markets.split())
    return bool(
        ("united" in words and "states" in words)
        or "us" in words
        or "usa" in words
        or "international" in words
        or "worldwide" in words
        or "global" in words
    )


CORE_NEW_HOSTS: tuple[str, ...] = (
    "ebay.com",
    "amazon.com",
    "walmart.com",
    "target.com",
    "bestbuy.com",
    "newegg.com",
    "bhphotovideo.com",
    "etsy.com",
    "mercari.com",
    "poshmark.com",
)


def is_shipping_unverified(source: Source) -> bool:
    """USD product evidence is a research lead, not proof of US delivery."""
    return source.evidence.upper() == "PAGE" and source.markets.lower().strip() == "usd; shipping unverified"

CORE_USED_HOSTS: tuple[str, ...] = (
    "ebay.com",
    "backmarket.com",
    "swappa.com",
    "mercari.com",
    "poshmark.com",
    "amazon.com",
    "walmart.com",
)


def rank_sources(
    product_title: str,
    *,
    condition: str = "any",
    limit: int = 6,
    require_domestic: bool = True,
) -> list[Source]:
    """Pick the most relevant sources for one product.

    A small core of large general marketplaces always comes first (they carry
    the widest catalogue and the most used/refurbished stock), then the best
    category matches from the library fill the remaining slots.
    """
    sources = load()
    if not sources:
        return []
    wanted_types = _CONDITION_TYPES.get(condition, _CONDITION_TYPES["any"])
    categories = infer_categories(product_title)
    pool = [source for source in sources if _is_domestic(source) or is_shipping_unverified(source)] if require_domestic else list(sources)
    if not pool:
        pool = list(sources)
    pool = [source for source in pool if source.evidence.upper() != "CANDIDATE" and source.host]

    picked: list[Source] = []
    seen: set[str] = set()

    def take(source: Source) -> None:
        if source.host in seen:
            return
        seen.add(source.host)
        picked.append(source)

    core_order = CORE_USED_HOSTS if condition == "used" else CORE_NEW_HOSTS
    by_host: dict[str, list[Source]] = {}
    for source in pool:
        by_host.setdefault(source.host, []).append(source)
    core_slots = max(3, limit - 2) if limit > 3 else limit
    for host in core_order:
        if len(picked) >= core_slots:
            break
        for source in by_host.get(host, []):
            if source.evidence.upper() == "CANDIDATE":
                continue
            take(source)
            break

    scored: list[tuple[float, Source]] = []
    for source in pool:
        if source.host in seen:
            continue
        score = _TYPE_WEIGHT.get(source.type, 0.0)
        if source.type in wanted_types:
            score += 2.0
        overlap = categories & set(source.category_tokens)
        if overlap:
            score += 4.0 * min(2, len(overlap))
        if "general" in source.category_tokens or "merchandise" in source.category_tokens:
            score += 2.0
        score += _market_weight(source)
        if source.type in {"marketplace", "hybrid"}:
            score += 1.5
        if source.evidence == "SEARCH":
            score -= 1.0
        scored.append((score, source))
    scored.sort(key=lambda pair: (-pair[0], pair[1].name.lower()))
    discoveries = [source for _, source in scored if is_shipping_unverified(source)
                   and categories & set(source.category_tokens)]
    # Keep known/core retailers first while allowing one category-matching new
    # merchant lead. Its delivery uncertainty remains in Source.markets.
    reserve = discoveries[:1] if limit > 3 else []
    for _, source in scored:
        if is_shipping_unverified(source):
            continue
        if len(picked) >= limit - len(reserve):
            break
        take(source)
    for source in reserve:
        if len(picked) < limit:
            take(source)
    return picked[:limit]


def site_search_queries(
    product_title: str,
    *,
    condition: str = "any",
    limit: int = 5,
    identifiers: str = "",
) -> list[tuple[str, str]]:
    """Return ``(host, query)`` pairs for ``site:`` searches."""
    queries: list[tuple[str, str]] = []
    for source in rank_sources(product_title, condition=condition, limit=limit):
        text = identifiers or product_title
        queries.append((source.host, f"site:{source.host} {text}"))
    return queries


def prompt_summary(limit: int = 24) -> str:
    """Compact routing rules plus top sources, for the research prompt."""
    sources = rank_sources("general goods electronics home", condition="any", limit=limit)
    if not sources:
        return ""
    rows = "\n".join(
        f"- {source.name} ({source.host}) · {source.type} · condition: {source.condition} · "
        f"{source.categories}"
        for source in sources
    )
    return (
        "## Retailer routing rules (from the online marketplace library)\n"
        "- Search by GTIN/UPC/EAN/ISBN or manufacturer part number (MPN) first, then exact model "
        "text; a title match alone is not enough.\n"
        "- Start with domestic fixed-price offers, then add used/refurbished listings when the "
        "buyer allows it. Compare like-for-like condition and unit count.\n"
        "- Compute landed_total = item subtotal + shipping and insurance + tax not already "
        "included + buyer/platform fees + pickup costs - confirmed unconditional discounts. "
        "Keep estimates labelled as estimates.\n"
        "- Follow every comparison or snippet lead to the actual merchant listing before "
        "quoting a price, and reject search/category/storefront URLs.\n"
        "- Never treat a missing shipping or tax figure as zero.\n"
        "\n### Highest-ranked sources for this kind of product\n"
        f"{rows}\n"
    )


def known_hosts() -> set[str]:
    return {source.host for source in load()}
