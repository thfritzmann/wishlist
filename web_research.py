"""Public web search and product-page metadata for wishlist research.

The module deliberately uses only the Python standard library.  Search and page
inspection are best-effort: retailers change their markup and sometimes block
automated requests, so every value returned here carries a source label.
"""

from __future__ import annotations

import base64
import html
import http.cookiejar
import ipaddress
import json
import os
import option_research
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Callable

try:  # Optional: the app ships with Selenium, but the module stays importable without it.
    import wishlist_browser as _browser
except Exception:  # pragma: no cover - only on machines without the module
    _browser = None

try:  # Retailer routing comes from the bundled marketplace library.
    import marketplace_library as _marketplace_library
except Exception:  # pragma: no cover - only if the module is missing
    _marketplace_library = None


APP_NAME = "Wishlist Researcher"
SEARCH_URL_RE = re.compile(
    r"(?:/search(?:/|\?|$)|/s/|/s\?|/sch/|/collections/|/category/|/b/|[?&](?:q|_nkw)=|/shop/[^\s?]*\?_nkw=)",
    re.IGNORECASE,
)
PERSONAL_CARE_RE = re.compile(
    r"\b(?:toothpaste|toothbrush|floss|mouthwash|shampoo|conditioner|face wash|face cleanser|body wash|beard oil|deodorant|lotion|moisturizer|lip balm|styling gel)\b",
    re.IGNORECASE,
)
LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)", re.IGNORECASE)
RAW_URL_RE = re.compile(r"(?<!\()https?://[^\s)>]+", re.IGNORECASE)
IMAGE_EXTENSION_RE = re.compile(r"\.(?:jpe?g|png|gif|webp|avif|bmp|svg|ico)(?:$|[?#])", re.IGNORECASE)


def looks_like_image_url(url: str) -> bool:
    """True when a URL points at an image file rather than a product page."""
    try:
        path = urllib.parse.urlsplit(str(url or "")).path
    except ValueError:
        return False
    return bool(IMAGE_EXTENSION_RE.search(path))


def markdown_table_cells(line: str) -> list[str]:
    """Split one Markdown table row, honoring escaped pipes inside cells."""
    stripped = str(line or "").strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith("\\|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped)]


def scan_markdown_links(text: str) -> tuple[list[tuple[int, int, str, str]], list[tuple[int, int]]]:
    """Find Markdown links while keeping image sources out of link results.

    Returns ``(links, spans)`` where each link is ``(start, end, label, url)``
    and ``spans`` covers every link or image construct in the text. A linked
    image ``[![alt](img)](url)`` yields one link ``(alt, url)``; a plain image
    ``![alt](img)`` yields no link. This prevents one table row from being
    counted as multiple products and keeps image URLs from becoming products.
    """
    text = str(text or "")
    links: list[tuple[int, int, str, str]] = []
    spans: list[tuple[int, int]] = []
    length = len(text)
    index = 0
    while index < length:
        bracket = text.find("[", index)
        if bracket < 0:
            break
        if bracket > 0 and text[bracket - 1] == "\\":
            index = bracket + 1
            continue
        is_image = bracket > 0 and text[bracket - 1] == "!" and not (bracket > 1 and text[bracket - 2] == "\\")
        depth = 0
        cursor = bracket
        close = -1
        while cursor < length:
            char = text[cursor]
            if char == "\\":
                cursor += 2
                continue
            if char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if depth == 0:
                    close = cursor
                    break
            cursor += 1
        if close < 0:
            break
        if close + 1 >= length or text[close + 1] != "(":
            index = bracket + 1
            continue
        dest_end = text.find(")", close + 2)
        if dest_end < 0:
            break
        raw_dest = text[close + 2:dest_end].strip()
        if raw_dest.startswith("<") and ">" in raw_dest:
            destination = raw_dest[1:raw_dest.index(">")].strip()
        else:
            destination = raw_dest.split()[0] if raw_dest else ""
        start = bracket - 1 if is_image else bracket
        end = dest_end + 1
        spans.append((start, end))
        if not is_image and destination:
            label = text[bracket + 1:close]
            stripped_label = label.lstrip()
            if stripped_label.startswith("!["):
                inner = stripped_label[2:]
                inner_close = inner.find("](")
                label = inner[:inner_close] if inner_close >= 0 else inner
            links.append((bracket, end, label.strip(), destination))
        index = end
    return links, spans
LIST_ITEM_RE = re.compile(r"^( *)(?:[-*+]|\d+[.)])\s+(.+)$")
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
NEED_RESEARCH_RE = re.compile(r"\bneed\s+research\b", re.IGNORECASE)
ALTERNATE_MARKER_RE = re.compile(
    r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?(?:[*_`~]{1,3})?\s*\(&\)\s*\d*\s*(?:->|→)?",
    re.IGNORECASE,
)
LEGACY_OPTION_RE = re.compile(
    r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?(?:[*_`~]{1,3})?\s*"
    r"(?:same product(?: from another source| elsewhere)?|exact same product|identical product|"
    r"cheaper alternative|alternative product|similar product\s+\d+)\s*:",
    re.IGNORECASE,
)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Cache-Control": "no-cache",
}
MOBILE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
READER_HEADERS = {
    "User-Agent": BROWSER_HEADERS["User-Agent"],
    "Accept": "text/plain,text/markdown;q=0.9,*/*;q=0.5",
}

TARGET_REDSKY_KEY = os.environ.get(
    "TARGET_REDSKY_KEY", "9f36aeafbe60771e321a7cc95a78140772ab3e96"
)
TARGET_DEFAULT_STORE = "3991"

_SEARCH_CACHE: dict[tuple[str, int], tuple[float, list[dict[str, str]]]] = {}
_SHOPPING_CACHE: dict[tuple[str, int], tuple[float, list[dict[str, str]]]] = {}
_SEARCH_LOCK = threading.Lock()
_LAST_SEARCH: dict[str, float] = {}
_DDG_BLOCKED_UNTIL = 0.0

_PAGE_CACHE: dict[tuple[str, str], tuple[float, dict[str, str]]] = {}
_PAGE_LOCK = threading.Lock()
_HOST_LOCKS: dict[str, threading.Lock] = {}
_HOST_LOCKS_GUARD = threading.Lock()
_HOST_SESSIONS: dict[str, urllib.request.OpenerDirector] = {}
_HOST_SESSIONS_GUARD = threading.Lock()
_TARGET_STORES: dict[str, str] = {}

SEARCH_CACHE_SECONDS = 15 * 60
PAGE_CACHE_SECONDS = 10 * 60
# A failed or unpriced lookup may be transient (bot wall, proxy throttle), so it
# must not poison retries or the next research run for the full cache window.
FAILED_PAGE_CACHE_SECONDS = 5
EBAY_TRANSLATE_LANGS = ("es", "fr", "de", "pt")



import product_url_policy as _url_policy


def _jsonld_scalar(value: object) -> str:
    """Retain a single explicit structured value without guessing missing data."""
    if isinstance(value, bool) or value is None:
        return ''
    if isinstance(value, (int, float)):
        try:
            if not Decimal(str(value)).is_finite():
                return ''
        except InvalidOperation:
            return ''
        return str(value)
    if isinstance(value, str):
        return ' '.join(html.unescape(value).split())[:500]
    if isinstance(value, list):
        values = {_jsonld_scalar(item) for item in value}
        values.discard('')
        return next(iter(values)) if len(values) == 1 else ''
    if isinstance(value, dict):
        if value.get('name') is not None:
            return _jsonld_scalar(value['name'])
        if value.get('value') is not None:
            amount = _jsonld_scalar(value['value'])
            unit = _jsonld_scalar(value.get('unitText') or value.get('unitCode'))
            return amount + unit if amount else ''
    return ''


def _primary_product_fields(product: dict | None) -> dict:
    """Carry identity/category fields from the selected primary Product only."""
    if not isinstance(product, dict):
        return {'brand': '', 'variants': {}, 'category': '', 'product_type': ''}
    aliases = {
        'color': 'color', 'colour': 'color', 'size': 'size', 'flavor': 'flavor',
        'flavour': 'flavor', 'scent': 'scent', 'generation': 'generation',
        'packcount': 'pack_count', 'numberofitems': 'pack_count', 'unitcount': 'pack_count',
        'capacity': 'capacity', 'storage': 'storage', 'storagecapacity': 'storage',
        'voltage': 'voltage', 'region': 'region', 'material': 'material', 'pattern': 'pattern',
    }
    variants = {}
    for raw_key, raw_value in product.items():
        key = aliases.get(re.sub(r'[^a-z0-9]', '', raw_key.lower()))
        value = _jsonld_scalar(raw_value) if key else ''
        if value:
            variants[key] = value[:120]
    category_value = product.get('category')
    if isinstance(category_value, list):
        category = '; '.join(dict.fromkeys(value for item in category_value if (value := _jsonld_scalar(item))))[:500]
    else:
        category = _jsonld_scalar(category_value)
    product_type = _jsonld_scalar(product.get('product_type') or product.get('productType'))
    for prop in _as_list(product.get('additionalProperty')):
        if not isinstance(prop, dict):
            continue
        name = re.sub(r'[^a-z0-9]', '', str(prop.get('name') or '').lower())
        value = _jsonld_scalar(prop.get('value'))
        if name in aliases and value:
            variants.setdefault(aliases[name], value[:120])
        elif name == 'category' and not category:
            category = value
        elif name in {'producttype', 'itemtype'} and not product_type:
            product_type = value
    return {'brand': _jsonld_scalar(product.get('brand'))[:200], 'variants': variants,
            'category': category, 'product_type': product_type}

def _require_public_product_url(url: str) -> None:
    if not _is_public_http_url(url, resolve_host=True):
        raise ValueError('Only public HTTP and HTTPS product URLs without embedded credentials can be fetched.')


def _host_matches(host: str, domain: str) -> bool:
    return _url_policy.host_matches(host, domain)


def _same_listing_url(left: str, right: str) -> bool:
    """Compare full listing URLs without generic path-prefix equivalence."""
    def key(url):
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or '').lower().rstrip('.').removeprefix('www.')
        query = [(name, value) for name, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
                 if not name.lower().startswith('utm_') and name.lower() not in {'gclid', 'fbclid', 'msclkid'}]
        return host, parsed.port, urllib.parse.unquote(parsed.path).rstrip('/'), tuple(sorted(query))
    try:
        if key(left) == key(right):
            return True
        left_host, right_host = key(left)[0], key(right)[0]
        if left_host != right_host or key(left)[3] != key(right)[3]:
            return False
        for host_pattern, id_pattern in PRODUCT_ID_PATTERNS:
            if not re.search(host_pattern, left_host):
                continue
            left_match = re.search(id_pattern, urllib.parse.urlsplit(left).path)
            right_match = re.search(id_pattern, urllib.parse.urlsplit(right).path)
            if left_match and right_match:
                return left_match.groups() == right_match.groups()
        return False
    except (ValueError, TypeError):
        return False


def _schema_types(value: object) -> set[str]:
    return {str(name).lower().rsplit('/', 1)[-1] for name in _as_list(value)}


def _jsonld_reference(page: _ProductPageParser, value: object, page_url: str = '') -> dict | None:
    """Resolve explicit graph references without treating unrelated Offers as primary."""
    if isinstance(value, dict) and any(key not in {'@id', '@type'} for key in value):
        return value
    reference = value.get('@id') if isinstance(value, dict) else value
    if not isinstance(reference, str) or not reference:
        return value if isinstance(value, dict) else None
    wanted = urllib.parse.urljoin(page_url, reference)
    found = [node for root in page.jsonld for node in _walk_dicts(root)
             if node.get('@id') and urllib.parse.urljoin(page_url, str(node['@id'])) == wanted
             and any(key not in {'@id', '@type'} for key in node)]
    distinct = {json.dumps(node, sort_keys=True, default=str): node for node in found}
    return next(iter(distinct.values())) if len(distinct) == 1 else None


def _price_context_urls(page: _ProductPageParser, page_url: str) -> list[str]:
    urls = [page_url] if page_url else []
    host = (urllib.parse.urlsplit(page_url).hostname or '').lower().removeprefix('www.')
    for raw in getattr(page, 'canonical_urls', []) + [page.meta.get('og:url', '')]:
        url = urllib.parse.urljoin(page_url, raw)
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme in {'http', 'https'} and (parsed.hostname or '').lower().removeprefix('www.') == host:
            urls.append(url)
    return list(dict.fromkeys(urls))


def _listing_variants(url: str) -> dict[str, str]:
    aliases = {'sku': 'sku', 'sku_id': 'sku', 'skuid': 'sku', 'sku-id': 'sku',
               'variant': 'variant', 'variant_id': 'variant', 'variantid': 'variant',
               'variation': 'variant', 'variation_id': 'variant', 'variationid': 'variant',
               'size': 'size', 'color': 'color', 'colour': 'color', 'capacity': 'capacity', 'storage': 'storage'}
    return {aliases[key.lower()]: value.strip().lower() for key, value in urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)
            if key.lower() in aliases and value.strip()}


def _selector_evidence(item: dict, requested: dict[str, str]) -> bool | None:
    """Compare one item's own URL/SKU/attributes with the requested selector."""
    fields = _primary_product_fields(item)['variants']
    explicit_url = {}
    for value in (item.get('url'), item.get('@id')):
        if value:
            explicit_url.update(_listing_variants(str(value)))
    unknown = False
    for key, wanted in requested.items():
        known = []
        if key in explicit_url:
            known.append(explicit_url[key])
        names = ('sku', 'sku_id', 'skuId', 'skuID') if key == 'sku' else ('variantID', 'variantId', 'variant_id') if key == 'variant' else ()
        known.extend(_jsonld_scalar(item[name]).lower() for name in names if _jsonld_scalar(item.get(name)))
        if key in fields:
            known.append(fields[key].lower())
        if key == 'variant' and not known:
            # An identical SKU/productID is positive evidence; an unrelated SKU
            # does not establish what a store's internal variant number means.
            if wanted in {_jsonld_scalar(item.get(name)).lower() for name in ('sku', 'productID')}:
                known.append(wanted)
        if any(value != wanted for value in known):
            return False
        if not known:
            unknown = True
    return None if unknown else True


def _variant_selection(item: dict, requested_url: str) -> bool | None:
    requested = _listing_variants(requested_url)
    if not requested:
        return True
    own = _selector_evidence(item, requested)
    if own is True or own is False:
        return own
    offers = [offer for offer in _as_list(item.get('offers')) if isinstance(offer, dict)]
    if not offers:
        return own
    # A Product can list one Offer per variant, each with its own variant URL.
    # The Product matches when any one of its Offers matches the requested
    # selector; do not merge every Offer URL into one contradictory value.
    results = [_selector_evidence(offer, requested) for offer in offers]
    if any(result is True for result in results):
        return True
    if results and all(result is False for result in results):
        return False
    return None


def _url_family_parts(url: str) -> tuple[str, str, str, list[str]] | None:
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or '').lower().rstrip('.').removeprefix('www.')
        path = urllib.parse.unquote(parsed.path).rstrip('/')
    except (TypeError, ValueError):
        return None
    if not host or not path:
        return None
    directory, _, filename = path.rpartition('/')
    stem = filename.rsplit('.', 1)[0].lower()
    tokens = [token for token in re.split(r'[^a-z0-9]+', stem) if token]
    return host, directory.lower(), stem, tokens


def _same_product_family_url(candidate: str, contexts: list[str]) -> bool:
    """Accept a sibling product/SKU URL in the same listing family only."""
    parts = _url_family_parts(candidate)
    if parts is None:
        return False
    host, directory, stem, tokens = parts
    code_tokens = {token for token in tokens if len(token) >= 4 and any(ch.isdigit() for ch in token)}
    for context in contexts:
        other = _url_family_parts(context)
        if other is None:
            continue
        other_host, other_directory, other_stem, other_tokens = other
        if host != other_host or directory != other_directory:
            continue
        if stem == other_stem:
            return True
        other_codes = {token for token in other_tokens if len(token) >= 4 and any(ch.isdigit() for ch in token)}
        if code_tokens & other_codes:
            return True
        shorter, longer = sorted((stem, other_stem), key=len)
        if len(shorter) >= 4 and longer.startswith(shorter) and longer[len(shorter)] in '-_.':
            return True
    return False


def _product_mismatch_reason(expected: dict, actual: dict) -> str:
    """Reject explicit identity/size/accessory contradictions, not arbitrary cheap prices."""
    shared_identity = False
    for key in ('sku', 'mpn', 'model', 'gtin', 'gtin8', 'gtin12', 'gtin13', 'gtin14', 'upc', 'ean', 'isbn'):
        left, right = _jsonld_scalar(expected.get(key)).lower(), _jsonld_scalar(actual.get(key)).lower()
        if left and right and left != right:
            return f'Conflicting {key} identifies a different product or variant.'
        if left and right and left == right:
            shared_identity = True
    left_fields, right_fields = _primary_product_fields(expected)['variants'], _primary_product_fields(actual)['variants']
    for key in left_fields.keys() & right_fields.keys():
        normalize = lambda value: re.sub(r'[^a-z0-9]', '', value.lower())
        if normalize(left_fields[key]) != normalize(right_fields[key]):
            return f'Conflicting {key} identifies a different variant.'
    if shared_identity:
        # An explicit shared SKU/GTIN/MPN binds the Offer to this exact Product;
        # do not then infer a conflict from the Product title's model tokens.
        return ''
    left_text = ' '.join([_jsonld_scalar(expected.get('name')), *left_fields.values()]).lower()
    right_text = ' '.join([_jsonld_scalar(actual.get('name')), _jsonld_scalar(actual.get('sku')), _jsonld_scalar(actual.get('model')), *right_fields.values()]).lower()
    def capacities(text):
        return {Decimal(number) * (1000 if unit == 'tb' else 1)
                for number, unit in re.findall(r'\b(\d+(?:\.\d+)?)\s*(tb|gb)\b', text)}
    left_capacity, right_capacity = capacities(left_text), capacities(right_text)
    if left_capacity and right_capacity and (not left_capacity & right_capacity or len(left_capacity) == 1 and not right_capacity <= left_capacity):
        return 'Storage capacity conflicts with the requested product.'
    def models(text):
        text = re.sub(r'\b\d+(?:\.\d+)?\s*(?:tb|gb|mb|mm|cm|oz|ml|mah|inch|inches|kg|g|lbs?|ft|m)\b', ' ', text)
        return {token for token in re.findall(r'[a-z0-9]+', text)
                if (re.search(r'[a-z]', token) and re.search(r'\d', token)) or token.isdigit() and 4 <= len(token) <= 7}
    left_models, right_models = models(left_text), models(right_text)
    if left_models and right_models and not left_models & right_models:
        return 'Model number conflicts with the requested product.'
    accessories = {'enclosure', 'adapter', 'cable', 'battery', 'charger', 'case', 'cage', 'mount', 'strap', 'cover'}
    left_words, right_words = set(re.findall(r'[a-z0-9]+', left_text)), set(re.findall(r'[a-z0-9]+', right_text))
    if (right_words & accessories) - (left_words & accessories):
        return 'The priced item is an accessory rather than the requested product.'
    return ''


def _select_primary_product(page: _ProductPageParser, page_title: str, page_url: str = '', *, requested_url: str | None = None) -> dict | None:
    """Choose a page-bound Product while retaining any requested variant selector."""
    requested_url = requested_url or page_url
    contexts = _price_context_urls(page, page_url)
    def same_base(left, right):
        clean = lambda url: urllib.parse.urlunsplit((*urllib.parse.urlsplit(url)[:3], '', ''))
        return _same_listing_url(clean(left), clean(right))
    def name_key(value):
        return re.sub(r'[^a-z0-9]+', ' ', _clean_title(str(value)).lower()).strip()
    def distinct(items):
        seen, ordered = set(), []
        for item in items:
            if not isinstance(item, dict) or not any(key not in {'@id', '@type'} for key in item):
                continue
            signature = json.dumps(item, sort_keys=True, default=str)
            if signature not in seen:
                seen.add(signature)
                ordered.append(item)
        return ordered
    nodes = [item for root in page.jsonld for item in _walk_dicts(root)]
    products = [item for item in nodes if 'product' in _schema_types(item.get('@type'))]
    wanted = name_key(page_title)
    expected = {'name': page_title or urllib.parse.unquote(urllib.parse.urlsplit(requested_url).path).replace('-', ' ')}
    requested_variants = _listing_variants(requested_url)

    # Shopify/WooCommerce commonly publish a ProductGroup with hasVariant child
    # Products. Select the variant named by the URL; otherwise use the store's
    # first/default variant rather than an aggregate minimum.
    selected_groups = []
    for group in (node for node in nodes if 'productgroup' in _schema_types(node.get('@type'))):
        group_name = name_key(group.get('name') or '')
        group_url = group.get('url') or group.get('@id')
        matches_group = bool(wanted and group_name == wanted) or bool(
            group_url and contexts and any(same_base(urllib.parse.urljoin(page_url, str(group_url)), url) for url in contexts))
        if not matches_group:
            continue
        variants = []
        for raw in _as_list(group.get('hasVariant')):
            resolved = _jsonld_reference(page, raw, page_url)
            if isinstance(resolved, dict):
                variants.append(resolved)
        if not variants:
            variants = [node for node in _walk_dicts(group) if node is not group and 'product' in _schema_types(node.get('@type'))]
        ordered = distinct(variants)
        if not ordered:
            continue
        compatible = []
        for variant in ordered:
            mismatch = _product_mismatch_reason(expected, variant)
            selection = _variant_selection(variant, requested_url)
            if mismatch or selection is False:
                continue
            compatible.append((variant, selection))
        if requested_variants:
            chosen = [variant for variant, selection in compatible if selection is True]
            if chosen:
                selected_groups.extend(chosen)
            continue
        if compatible:
            selected_groups.append(compatible[0][0])
    group_unique = distinct(selected_groups)
    if len(group_unique) == 1:
        page.price_selection = {'status': 'unverified', 'reason': '', 'requested_url': requested_url}
        return group_unique[0]
    if len(group_unique) > 1:
        page.price_selection = {'status': 'ambiguous', 'reason': 'Multiple ProductGroup variants match this page; no single price is established.',
                                'requested_url': requested_url}
        return None

    main_ids = set()
    for node in nodes:
        if not {'webpage', 'itempage'} & _schema_types(node.get('@type')):
            continue
        node_url = node.get('url') or node.get('@id')
        if node_url and contexts and not any(same_base(urllib.parse.urljoin(page_url, str(node_url)), url) for url in contexts):
            continue
        for value in _as_list(node.get('mainEntity')):
            entity = _jsonld_reference(page, value, page_url)
            if entity is not None:
                main_ids.add(id(entity))
    scored, rejected = [], []
    for item in products:
        mismatch = _product_mismatch_reason(expected, item)
        variant = _variant_selection(item, requested_url)
        if mismatch or variant is False:
            rejected.append(mismatch or 'Product does not match the requested variant selector.')
            continue
        score = 0
        raw_url = item.get('url')
        if raw_url and page_url:
            item_url = urllib.parse.urljoin(page_url, str(raw_url))
            if not any(same_base(item_url, url) for url in contexts):
                rejected.append('Structured Product points to a different listing URL.')
                continue
            score = 100
        if id(item) in main_ids:
            score = max(score, 90)
        if wanted and name_key(item.get('name') or '') == wanted:
            score = max(score, 60)
        if not score and wanted and len(products) == 1:
            left_tokens = set(wanted.split())
            right_tokens = set(name_key(item.get('name') or '').split()) - {'the', 'and', 'for', 'with', 'new'}
            overlap = len(left_tokens & right_tokens) / max(1, len(right_tokens))
            if right_tokens and overlap >= 0.5:
                score = 40
        if score and variant is True and requested_variants:
            score += 200
        if score:
            scored.append((score, item))
    if scored:
        best_score = max(score for score, _ in scored)
        best = {json.dumps(item, sort_keys=True, default=str): item for score, item in scored if score == best_score}
        if len(best) == 1:
            page.price_selection = {'status': 'unverified', 'reason': '', 'requested_url': requested_url}
            return next(iter(best.values()))
        status, reason = 'ambiguous', 'Multiple primary Products or variants match this page; no single price is established.'
    elif rejected:
        status, reason = 'rejected', rejected[0]
    elif any('productgroup' in _schema_types(node.get('@type')) for node in nodes):
        status, reason = 'ambiguous', 'Product-group data does not identify a selected purchasable variant.'
    else:
        status, reason = 'unverified', 'No matching primary Product was found in structured page data.'
    page.price_selection = {'status': status, 'reason': reason, 'requested_url': requested_url}
    return None

class SearchBlocked(RuntimeError):
    """Raised when a search provider returns its bot-challenge page."""


def _host_lock(host: str) -> threading.Lock:
    """Serialize requests to one retailer so parallel research does not trip rate limits."""
    with _HOST_LOCKS_GUARD:
        return _HOST_LOCKS.setdefault(host.removeprefix("www."), threading.Lock())


def _session_opener(host: str) -> urllib.request.OpenerDirector:
    """Return a cookie-aware opener primed by the retailer's home page."""
    key = host.removeprefix("www.")
    with _HOST_SESSIONS_GUARD:
        opener = _HOST_SESSIONS.get(key)
    if opener is not None:
        return opener
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar), _PublicRedirectHandler()
    )
    with _HOST_SESSIONS_GUARD:
        _HOST_SESSIONS[key] = opener
    try:
        opener.open(
            urllib.request.Request(f"https://{host}/", headers=BROWSER_HEADERS),
            timeout=option_research.remaining_timeout(10),
        ).close()
    except (OSError, urllib.error.URLError, TimeoutError, ValueError):
        pass
    return opener


def _is_public_http_url(url: str, *, resolve_host: bool = False) -> bool:
    return _url_policy.is_public_http_url(url, resolve_host=resolve_host)


class _PublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_public_http_url(newurl, resolve_host=True):
            raise ValueError("The page redirected to a non-public address; the request was stopped.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_public_url(
    url: str,
    *,
    timeout: int,
    limit: int = 2_000_000,
    headers: dict[str, str] | None = None,
    content_types: set[str] | None = None,
    use_session: bool = False,
):
    option_research.check_deadline()
    if not _is_public_http_url(url, resolve_host=True):
        raise ValueError("Only public HTTP and HTTPS product pages can be fetched.")
    request = urllib.request.Request(url, headers={**BROWSER_HEADERS, **(headers or {})})
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    opener = _session_opener(host) if use_session else urllib.request.build_opener(_PublicRedirectHandler())
    attempts = 1 if option_research.network_limited() else 3
    for attempt in range(attempts):
        try:
            with opener.open(request, timeout=option_research.remaining_timeout(timeout)) as response:
                content_type = response.headers.get_content_type()
                charset = response.headers.get_content_charset() or "utf-8"
                if content_types and content_type not in content_types:
                    return response.geturl(), b"", charset
                return response.geturl(), response.read(limit), charset
        except urllib.error.HTTPError as exc:
            if exc.code not in {408, 425, 429, 500, 502, 503, 504} or attempt >= attempts - 1:
                raise
            retry_after = (exc.headers.get("Retry-After") or "").strip() if exc.headers else ""
            try:
                delay = float(retry_after)
            except ValueError:
                delay = 1.5 * (attempt + 1)
            option_research.bounded_sleep(min(delay, 8.0))


def _decode(body: bytes, charset: str) -> str:
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# URL identity helpers
# ---------------------------------------------------------------------------

# Retailers append campaign parameters that change on every visit.  Comparing
# the raw strings therefore reports "changed" links that are the same product.
TRACKING_PARAM_NAMES = {
    "gclid", "gclsrc", "dclid", "fbclid", "msclkid", "yclid", "twclid", "igshid",
    "mc_cid", "mc_eid", "mkt_tok", "ref", "ref_", "ref_src", "referrer", "referer",
    "source", "src", "campaign", "tag", "aff", "affid", "affiliate", "clickid",
    "cmp", "srsltid", "th", "psc", "smid", "keywords", "qid", "sr", "sprefix",
    "crid", "sp_csd", "linkcode", "creative", "creativeasin", "ascsubtag", "pd_rd_r",
    "pd_rd_w", "pd_rd_wg", "pf_rd_i", "pf_rd_m", "pf_rd_p", "pf_rd_r", "pf_rd_s",
    "pf_rd_t", "_encoding", "ie", "sei", "language", "locale", "tracking_id",
}

PRODUCT_ID_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"(?:^|\.)amazon\.(?:com|ca|co\.uk|de|fr|it|es|co\.jp|com\.au|in|com\.br|com\.mx)$", r"/(?:dp|gp/product|gp/aw/d|exec/obidos/asin)/([A-Za-z0-9]{10})"),
    (r"(?:^|\.)target\.com$", r"/A-(\d+)"),
    (r"(?:^|\.)walmart\.com$", r"/ip/(?:[^/]+/)?(\d+)"),
    (r"(?:^|\.)bestbuy\.com$", r"/(\d{6,})(?:\.p)?"),
    (r"(?:^|\.)ebay\.com$", r"/itm/(?:[^/]+/)?(\d{9,})"),
    (r"(?:^|\.)etsy\.com$", r"/listing/(\d+)"),
    (r"(?:^|\.)homedepot\.com$", r"/(\d{6,})"),
    (r"(?:^|\.)lowes\.com$", r"/pd/(?:[^/]+/)?(\d+)"),
    (r"(?:^|\.)bhphotovideo\.com$", r"/product/(\d+)"),
    (r"(?:^|\.)iherb\.com$", r"/pr/([^/?#]+)"),
    (r"(?:^|\.)chewy\.com$", r"/(?:dp|app)/[^/]+/(\d+)"),
    (r"(?:^|\.)wayfair\.com$", r"/pdp/([A-Za-z0-9_-]+)"),
    (r"(?:^|\.)newegg\.com$", r"/p/([A-Za-z0-9_-]+)"),
    (r"(?:^|\.)costco\.com$", r"/(\d{6,})"),
    (r"(?:^|\.)staples\.com$", r"/(\d{6,})"),
    (r"(?:^|\.)officedepot\.com$", r"/(\d{6,})"),
    (r"(?:^|\.)kohls\.com$", r"/prd/(\d+)"),
    (r"(?:^|\.)macys\.com$", r"/(\d{6,})"),
    (r"(?:^|\.)nike\.com$", r"/([A-Z]{2}\d{4}-\d{3})"),
    (r"(?:^|\.)backmarket\.com$", r"/([a-z0-9-]+)/([a-z0-9]+)$"),
    (r"(?:^|\.)swappa\.com$", r"/([a-z0-9-]+)/([a-z0-9-]+)$"),
)


def _is_tracking_param(name: str) -> bool:
    lowered = name.lower()
    if lowered in TRACKING_PARAM_NAMES:
        return True
    return (
        lowered.startswith(("utm_", "pf_rd_", "_trk", "trk_", "pk_", "mtm_", "hsa_", "cvid"))
        or lowered.endswith(("_ref", "_cid"))
    )


def normalize_product_url(url: str) -> str:
    """Return a stable comparison key: no tracking params, no fragment, no slash noise."""
    url = (url or "").strip()
    if not url:
        return ""
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    path = urllib.parse.unquote(parsed.path or "/")
    path = re.sub(r"/{2,}", "/", path)
    if len(path) > 1:
        path = path.rstrip("/")
    kept = []
    for name, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False):
        if _is_tracking_param(name):
            continue
        kept.append(f"{name.lower()}={value}")
    kept.sort()
    query = "&".join(kept)
    return f"{host}{path.lower()}" + (f"?{query}" if query else "")


def product_identity(url: str) -> str:
    """Return ``host:item-id`` when a retailer exposes a stable product id."""
    parsed = urllib.parse.urlsplit((url or "").strip())
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    path = urllib.parse.unquote(parsed.path or "")
    for host_pattern, id_pattern in PRODUCT_ID_PATTERNS:
        if re.search(host_pattern, host):
            match = re.search(id_pattern, path)
            if match:
                ident = "-".join(group for group in match.groups() if group)
                return f"{host}:{ident.lower()}"
    tail = path.rstrip("/").rsplit("/", 1)[-1]
    tail = re.sub(r"\.(?:html?|php|aspx?)$", "", tail, flags=re.IGNORECASE)
    if tail and len(tail) >= 6 and re.search(r"\d", tail):
        return f"{host}:{tail.lower()}"
    return ""


def urls_equivalent(left: str, right: str) -> bool:
    """True when two links point at the same product listing."""
    if not left or not right:
        return False
    if left.strip() == right.strip():
        return True
    left_norm, right_norm = normalize_product_url(left), normalize_product_url(right)
    if left_norm and left_norm == right_norm:
        return True
    left_id, right_id = product_identity(left), product_identity(right)
    if left_id and left_id == right_id:
        return True
    # Same host and one path extends the other (e.g. added slug or breadcrumb).
    left_host = urllib.parse.urlsplit(left).hostname or ""
    right_host = urllib.parse.urlsplit(right).hostname or ""
    if left_host.removeprefix("www.") == right_host.removeprefix("www."):
        left_path = normalize_product_url(left).split("?", 1)[0]
        right_path = normalize_product_url(right).split("?", 1)[0]
        if left_path and right_path and left_path != right_path:
            shorter, longer = sorted((left_path, right_path), key=len)
            if longer.startswith(shorter) and longer[len(shorter):].startswith(("/", "-")):
                return True
    return False


def canonical_url_for(url: str, candidates: list[str]) -> str:
    """Return the supplied URL that ``url`` refers to, or an empty string."""
    if not url:
        return ""
    for candidate in candidates:
        if candidate == url:
            return candidate
    for candidate in candidates:
        if urls_equivalent(url, candidate):
            return candidate
    return ""


def _strip_tags(value: str) -> str:
    text = html.unescape(html.unescape(re.sub(r"<[^>]+>", " ", value)))
    return " ".join(text.split())


def _browser_enabled() -> bool:
    return _browser is not None and _browser.enabled()


_CHALLENGE_DOCUMENT_MARKERS = (
    "robot or human",
    "access to this page has been denied",
    "px-captcha",
    "captcha.px-",
    "please enable js and disable any ad blocker",
    "pardon our interruption",
    "something went wrong on our end",
    "quick verification",
    "press & hold to confirm",
)


def _document_challenged(document: str, url: str = "") -> bool:
    """True when a raw response is a bot wall/error shell rather than a page."""
    if not document or not document.strip():
        return True
    match = re.search(r"<title[^>]*>(.*?)</title>", document, re.S | re.IGNORECASE)
    if match:
        title = _strip_tags(match.group(1))
        if title and not _valid_page_title(title):
            return True
    lowered = document[:20000].lower()
    if "px-captcha" in lowered or "captcha.px-" in lowered:
        return True
    if len(document) < 50_000 and any(marker in lowered for marker in _CHALLENGE_DOCUMENT_MARKERS):
        return True
    return False


def _open_document(url: str, *, timeout: int = 25, prefer_mobile: bool = False) -> tuple[str, str]:
    """Fetch a product page as HTML, preferring the headless browser.

    Returns ``(final_url, document)``.  When the browser is unavailable or the
    page comes back as a bot challenge the plain HTTP path is used instead, so a
    machine without Chrome still produces results. Walmart serves a reliable
    mobile page to a plain unprimed request while blocking the browser and
    cookie-primed sessions, so ``prefer_mobile`` tries that path first.
    """
    option_research.check_deadline()
    _require_public_product_url(url)
    host = (urllib.parse.urlsplit(url).hostname or "").lower()

    def raw_attempt(headers: dict[str, str], *, use_session: bool) -> tuple[str, str]:
        final_url, body, charset = _open_public_url(
            url, timeout=timeout, limit=4_000_000, headers=headers, use_session=use_session
        )
        document = _decode(body, charset)
        if _document_challenged(document, final_url):
            raise ValueError("The page came back as a bot challenge instead of product content.")
        return final_url, document

    if prefer_mobile or _host_matches(host, "walmart.com"):
        attempts = 1 if option_research.network_limited() else 3
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                return raw_attempt(MOBILE_HEADERS, use_session=False)
            except Exception as exc:
                last_error = exc
                if attempt < attempts - 1:
                    option_research.bounded_sleep(1.0 + attempt * 1.5)
        if _host_matches(host, "walmart.com"):
            raise last_error if last_error is not None else ValueError("Walmart served a bot challenge page.")

    if _browser_enabled():
        try:
            page = _browser.fetch_html(url, timeout=option_research.remaining_timeout(timeout))
            document = str(page.get("html") or "")
            if document.strip() and not _document_challenged(document, str(page.get("url") or url)):
                return str(page.get("url") or url), document
        except Exception:
            # BrowserUnavailable / BrowserBlocked / driver crash: fall through.
            pass

    last_error: Exception | None = None
    for headers, use_session in ((BROWSER_HEADERS, True), (MOBILE_HEADERS, False)):
        try:
            return raw_attempt(headers, use_session=use_session)
        except Exception as exc:
            last_error = exc
    if last_error is not None:
        raise last_error
    raise ValueError("No page content was returned.")


def _as_list(value: object) -> list[object]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def extract_product_links(markdown: str) -> list[dict[str, str]]:
    """Extract source products from mixed list, bare-link, and simple CSV rows.

    Nested options, labeled references after a product, and excluded heading
    blocks remain outside the original-product set. Markdown destinations may
    use angle brackets. Raw URLs inside a Markdown destination are not counted
    a second time, while raw URLs elsewhere on that same row are retained.
    """
    import csv

    lines: list[str] = []
    skipped_depth: int | None = None
    for line in markdown.splitlines():
        heading = HEADING_RE.match(line)
        if heading:
            depth = len(heading.group(1))
            if skipped_depth is None or depth <= skipped_depth:
                skipped_depth = depth if NEED_RESEARCH_RE.search(heading.group(2)) else None
        if skipped_depth is None:
            lines.append(line)

    link_pattern = re.compile(
        r"\[([^\]]*)\]\(\s*(?:<(https?://[^>\s]+)>|(https?://[^)\s]+))\s*\)",
        re.IGNORECASE,
    )
    raw_pattern = re.compile(r"https?://[^\s)>]+", re.IGNORECASE)
    image_syntax = re.compile(r"!\[[^\]]*\]\([^)]*\)")
    reference_pattern = re.compile(r"\b(?:alternate|retailer|ewg|source|reference|listing|catalog)\b", re.IGNORECASE)
    rows = [LIST_ITEM_RE.match(line) for line in lines]
    indents = [len(row.group(1)) for row in rows if row]
    has_bare_source = any(
        row is None and not HEADING_RE.match(line)
        and len(line) == len(line.lstrip(" \t")) and raw_pattern.search(line)
        for line, row in zip(lines, rows)
    )
    top_indent = min(indents + ([0] if has_bare_source else []), default=0)
    section = ""
    entries: list[dict[str, str]] = []
    for line, row in zip(lines, rows):
        heading = HEADING_RE.match(line)
        if heading:
            section = heading.group(2).strip()
            continue
        if ALTERNATE_MARKER_RE.match(line) or LEGACY_OPTION_RE.match(line):
            # Never treat a program-pulled alternate as a new source product,
            # even when pasted back with flattened indentation.
            continue
        if row:
            if len(row.group(1)) != top_indent:
                continue
            body = row.group(2)
        else:
            # Indented continuation prose/links belong to their product block.
            if line and len(line) - len(line.lstrip(" \t")) > top_indent:
                continue
            body = line

        cells = [body]
        stripped_body = body.strip()
        if stripped_body.startswith("|") and stripped_body.count("|") >= 2:
            # One product table row is one product: the name cell carries the
            # product link, while image and price cells must never add entries.
            cells = markdown_table_cells(stripped_body)
        elif "," in body and not link_pattern.search(body):
            try:
                parsed = next(csv.reader([body], skipinitialspace=True))
                if len(parsed) > 1 and any(raw_pattern.search(cell) for cell in parsed):
                    cells = parsed
            except (csv.Error, StopIteration):
                pass
        candidates: list[tuple[str, str]] = []
        for cell in cells:
            links, spans = scan_markdown_links(cell)
            located = [(start, label.strip(), url) for start, _, label, url in links
                       if re.match(r"https?://", url, re.IGNORECASE)]
            located.extend(
                (match.start(), "", match.group(0))
                for match in raw_pattern.finditer(cell)
                if not any(start <= match.start() < end for start, end in spans)
            )
            for _, label, raw_url in sorted(located):
                url = raw_url.rstrip(".,;:)]}\"'")
                if looks_like_image_url(url):
                    continue
                if candidates and reference_pattern.search(label):
                    continue
                if url not in [existing_url for _, existing_url in candidates]:
                    candidates.append((label, url))
        fallback = image_syntax.sub("", body)
        fallback = link_pattern.sub(lambda match: match.group(1), fallback)
        fallback = raw_pattern.sub("", fallback).strip(" -*+,:;()\t\"'")
        for label, url in candidates:
            entries.append({"name": label or fallback, "url": url, "section": section})
    return entries


# ---------------------------------------------------------------------------
# Search providers
# ---------------------------------------------------------------------------


class _SearchResultParser(HTMLParser):
    """Parse DuckDuckGo's non-JavaScript result page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self.current: dict[str, str] | None = None
        self.capture: str | None = None
        self.buffer: list[str] = []

    def _finish_capture(self) -> None:
        if self.current is not None and self.capture:
            self.current[self.capture] = " ".join(" ".join(self.buffer).split())
        self.capture = None
        self.buffer = []

    def _finish_result(self) -> None:
        self._finish_capture()
        if self.current and self.current.get("title") and self.current.get("url"):
            self.results.append(self.current)
        self.current = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        classes = set(values.get("class", "").split())
        if tag == "div" and "result" in classes:
            self._finish_result()
            self.current = {"title": "", "url": "", "snippet": ""}
        elif tag == "a" and "result__a" in classes:
            if self.current is None:
                self.current = {"title": "", "url": "", "snippet": ""}
            elif self.current.get("url") and self.current.get("title"):
                self._finish_result()
                self.current = {"title": "", "url": "", "snippet": ""}
            self._finish_capture()
            self.current["url"] = values.get("href", "")
            self.capture = "title"
        elif tag == "a" and "result__snippet" in classes:
            if self.current is None:
                self.current = {"title": "", "url": "", "snippet": ""}
            self._finish_capture()
            self.capture = "snippet"

    def handle_data(self, data: str) -> None:
        if self.capture:
            self.buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._finish_capture()

    def close(self) -> None:
        super().close()
        self._finish_result()


def _decode_bing_redirect(url: str) -> str:
    url = html.unescape(url).strip()
    if url.startswith("//"):
        url = "https:" + url
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if _host_matches(host, "bing.com") and parsed.path.startswith("/ck/a"):
        raw = urllib.parse.parse_qs(parsed.query).get("u", [""])[0]
        if raw.startswith("a1"):
            token = raw[2:]
            token += "=" * ((4 - len(token) % 4) % 4)
            try:
                return base64.urlsafe_b64decode(token).decode("utf-8", errors="replace")
            except (ValueError, UnicodeDecodeError):
                return ""
    return url


SEARCH_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "site", "com", "www",
    "http", "https", "buy", "price", "prices", "cheap", "cheaper", "alternative",
    "product", "products", "online", "best", "new", "sale", "shop", "store",
}


def _query_tokens(value: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9]+", value.lower())
    return {token for token in tokens if len(token) > 2 and token not in SEARCH_STOPWORDS}


def _resolve_bing_offer(href: str) -> str:
    """Follow a Bing Shopping ad link to the direct merchant product URL."""
    href = html.unescape(href).strip()
    parsed_offer = urllib.parse.urlsplit(href)
    if not (_host_matches(parsed_offer.hostname or "", "bing.com") and parsed_offer.path.startswith("/aclick")):
        return _clean_result_url(href)
    parsed = urllib.parse.urlsplit(href)
    raw = urllib.parse.parse_qs(parsed.query).get("u", [""])[0]
    if not raw:
        return ""
    token = raw + "=" * ((4 - len(raw) % 4) % 4)
    try:
        target = base64.urlsafe_b64decode(token).decode("utf-8", errors="replace")
    except (ValueError, UnicodeDecodeError):
        return ""
    target = urllib.parse.unquote(target)
    if not _is_public_http_url(target):
        return ""
    if option_research.network_limited():
        return _clean_result_url(target)
    try:
        final_url, _, _ = _open_public_url(
            target,
            timeout=15,
            limit=200_000,
            content_types={"text/html", "application/xhtml+xml", "text/plain"},
        )
    except (OSError, urllib.error.URLError, TimeoutError, ValueError):
        return ""
    parsed_final = urllib.parse.urlsplit(final_url)
    query = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(parsed_final.query, keep_blank_values=True)
        if key.lower() not in {"msclkid", "gclid", "gclsrc", "tcid", "fbclid"}
    ]
    return urllib.parse.urlunsplit(
        (parsed_final.scheme, parsed_final.netloc, parsed_final.path, urllib.parse.urlencode(query), "")
    )


def bing_shopping_search(query: str, limit: int = 6) -> list[dict[str, str]]:
    """Return merchant offers (title, price, seller, direct URL) from Bing Shopping."""
    query = " ".join(query.split())
    if not query:
        return []
    limit = max(1, min(10, int(limit)))
    key = (query.lower(), limit)
    with _SEARCH_LOCK:
        cached = _SHOPPING_CACHE.get(key)
        if cached and time.monotonic() - cached[0] < SEARCH_CACHE_SECONDS:
            return [dict(item) for item in cached[1]]
    _throttle("bing-shopping", 1.5)
    url = "https://www.bing.com/shop?" + urllib.parse.urlencode(
        {"q": query, "setlang": "en-us", "cc": "us"}
    )
    try:
        _, body, charset = _open_public_url(
            url,
            timeout=20,
            limit=4_000_000,
            headers={"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"},
            content_types={"text/html", "application/xhtml+xml"},
        )
    except (OSError, urllib.error.URLError, TimeoutError, ValueError):
        return []
    if not body:
        return []
    document = _decode(body, charset)
    starts = [match.start() for match in re.finditer(r'data-offerId="\d+"', document)]
    offers: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, start in enumerate(starts):
        if len(offers) >= limit:
            break
        end = starts[index + 1] if index + 1 < len(starts) else min(len(document), start + 9_000)
        card = document[start:end]
        title_match = re.search(r'br-offTtl.*?<span title="([^"]+)"', card, re.S)
        price_match = re.search(r'<div class="br-price">\s*\$([\d,]+\.\d{2})', card)
        link_match = re.search(r'<a class="br-offLink"[^>]*href="([^"]+)"', card)
        if not title_match or not price_match or not link_match:
            continue
        title = html.unescape(title_match.group(1)).strip()
        price_value = price_match.group(1).replace(",", "")
        seller_match = re.search(r'br-offSlrTxt">([^<]+)', card)
        seller = html.unescape(seller_match.group(1)).strip() if seller_match else ""
        product_url = _resolve_bing_offer(link_match.group(1))
        if not product_url or product_url in seen:
            continue
        seen.add(product_url)
        offers.append(
            {
                "title": title,
                "price": f"${float(price_value):,.2f}",
                "price_value": f"{float(price_value):.2f}",
                "seller": seller,
                "url": product_url,
                "engine": "Bing Shopping",
            }
        )
    with _SEARCH_LOCK:
        _SHOPPING_CACHE[key] = (time.monotonic(), [dict(item) for item in offers])
    return offers


def _result_relevant(query: str, title: str, snippet: str, url: str) -> bool:
    """Reject search-engine filler results that do not mention the query."""
    site_match = re.search(r"\bsite:([a-z0-9.-]+)", query, re.IGNORECASE)
    if site_match:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if not _host_matches(host, site_match.group(1)):
            return False
    query_tokens = _query_tokens(query)
    if not query_tokens:
        return True
    result_tokens = _query_tokens(f"{title} {snippet} {url}")
    overlap = query_tokens & result_tokens
    required = 2 if len(query_tokens) >= 3 else 1
    return len(overlap) >= required


def _clean_result_url(url: str) -> str:
    url = html.unescape(url).strip()
    if url.startswith("//"):
        url = "https:" + url
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if _host_matches(host, "duckduckgo.com"):
        target = urllib.parse.parse_qs(parsed.query).get("uddg", [""])[0]
        if target:
            url = urllib.parse.unquote(target)
        else:
            return ""
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
    url = _decode_bing_redirect(url)
    if not url:
        return ""
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if _host_matches(host, "duckduckgo.com") or _host_matches(host, "bing.com"):
        # An unresolved nested search/ad redirect is not a merchant result.
        return ""
    if not _is_public_http_url(url):
        return ""
    if SEARCH_URL_RE.search(parsed.path + "?" + parsed.query):
        return ""
    return url


def _bing_results(document: str, query: str, limit: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for block in re.findall(r'<li class="b_algo[^"]*".*?</li>', document, re.S):
        heading = re.search(r"<h2[^>]*>(.*?)</h2>", block, re.S)
        if not heading:
            continue
        link = re.search(r'<a[^>]+href="([^"]+)"', heading.group(1), re.S)
        if not link:
            continue
        title = _strip_tags(heading.group(1))
        url = _clean_result_url(link.group(1))
        if not title or not url or url in seen:
            continue
        snippet_match = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        snippet = _strip_tags(snippet_match.group(1))[:280] if snippet_match else ""
        if not _result_relevant(query, title, snippet, url):
            continue
        seen.add(url)
        results.append({"title": title, "url": url, "snippet": snippet, "engine": "Bing"})
        if len(results) >= limit:
            break
    return results


def _bing_rss_results(document: str, query: str, limit: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    try:
        root = ET.fromstring(document)
    except ET.ParseError:
        return results
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        url = _clean_result_url(item.findtext("link") or "")
        snippet = _strip_tags(item.findtext("description") or "")[:280]
        if not title or not url or url in seen:
            continue
        if not _result_relevant(query, title, snippet, url):
            continue
        seen.add(url)
        results.append({"title": html.unescape(title), "url": url, "snippet": snippet, "engine": "Bing RSS"})
        if len(results) >= limit:
            break
    return results


def _throttle(name: str, minimum_interval: float) -> None:
    with _SEARCH_LOCK:
        now = time.monotonic()
        wait = _LAST_SEARCH.get(name, 0.0) + minimum_interval - now
        if wait > 0:
            option_research.bounded_sleep(wait)
        _LAST_SEARCH[name] = time.monotonic()


def _search_duckduckgo(query: str, limit: int) -> list[dict[str, str]]:
    # The former html.duckduckgo.com host now returns a 202 bot challenge.
    # duckduckgo.com/html/ still serves the same non-JavaScript results.
    _throttle("duckduckgo", 2.0)
    url = "https://duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query, "kl": "us-en"})
    _, body, charset = _open_public_url(
        url,
        timeout=20,
        limit=3_000_000,
        headers={
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
            "Referer": "https://duckduckgo.com/",
        },
        content_types={"text/html", "application/xhtml+xml"},
    )
    if not body:
        return []
    return _duckduckgo_results(_decode(body, charset), query, limit)


def _duckduckgo_results(document: str, query: str, limit: int) -> list[dict[str, str]]:
    """Use the same result parsing for HTTP and optional rendered search HTML."""
    if "anomaly" in document.lower() and "result__a" not in document:
        raise SearchBlocked("DuckDuckGo returned a bot challenge.")
    parser = _SearchResultParser()
    parser.feed(document)
    parser.close()
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for result in parser.results:
        url = _clean_result_url(result["url"])
        if not url or url in seen:
            continue
        snippet = result.get("snippet", "")[:280]
        if not _result_relevant(query, result["title"], snippet, url):
            continue
        seen.add(url)
        results.append(
            {
                "title": result["title"],
                "url": url,
                "snippet": snippet,
                "engine": "DuckDuckGo",
            }
        )
        if len(results) >= limit:
            break
    return results


def _search_duckduckgo_browser(query: str, limit: int) -> list[dict[str, str]]:
    """One optional browser attempt within the enclosing option deadline."""
    if _browser is None or not _browser.enabled():
        return []
    option_research.check_deadline()
    url = "https://duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query, "kl": "us-en"})
    page = _browser.fetch_html(url, timeout=option_research.remaining_timeout(20), scroll=False)
    results = _duckduckgo_results(str(page.get("html") or ""), query, limit)
    for result in results:
        result["engine"] = "DuckDuckGo (browser)"
    return results


def _search_bing(query: str, limit: int) -> list[dict[str, str]]:
    _throttle("bing", 1.2)
    url = "https://www.bing.com/search?" + urllib.parse.urlencode(
        {"q": query, "count": str(max(limit, 10)), "setlang": "en-us", "cc": "us"}
    )
    _, body, charset = _open_public_url(
        url,
        timeout=20,
        limit=2_000_000,
        headers={"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"},
        content_types={"text/html", "application/xhtml+xml"},
    )
    if not body:
        return []
    return _bing_results(_decode(body, charset), query, limit)


def _search_bing_rss(query: str, limit: int) -> list[dict[str, str]]:
    _throttle("bing-rss", 1.0)
    url = "https://www.bing.com/search?" + urllib.parse.urlencode(
        {"q": query, "format": "rss", "count": str(max(limit, 10)), "setlang": "en-us", "cc": "us"}
    )
    _, body, charset = _open_public_url(
        url,
        timeout=20,
        limit=1_500_000,
        headers={"Accept": "application/rss+xml,application/xml,text/xml;q=0.9,*/*;q=0.5"},
        content_types={"application/rss+xml", "application/xml", "text/xml", "text/html"},
    )
    if not body:
        return []
    return _bing_rss_results(_decode(body, charset), query, limit)


def duckduckgo_blocked() -> bool:
    """True while a recent DuckDuckGo bot-challenge cooldown is active."""
    return time.monotonic() < _DDG_BLOCKED_UNTIL


def note_duckduckgo_blocked(seconds: float = 90) -> None:
    """Share a bot-challenge cooldown with other search callers."""
    global _DDG_BLOCKED_UNTIL
    _DDG_BLOCKED_UNTIL = max(_DDG_BLOCKED_UNTIL, time.monotonic() + max(1.0, float(seconds)))


def duckduckgo_search(query: str, limit: int = 4) -> list[dict[str, str]]:
    """Search the public web, falling back across providers when one is blocked.

    Bounded option searches can use the enabled app browser for DuckDuckGo
    before Bing RSS. General callers retain the HTTP-only provider fallback.
    """
    query = " ".join(query.split())
    if not query:
        return []
    # Parse more of the same SERP for option discovery; ordinary callers retain
    # their existing default limits and no extra request is needed for more rows.
    limit = max(1, min(15, int(limit)))
    key = (query.lower(), limit)
    now = time.monotonic()
    with _SEARCH_LOCK:
        cached = _SEARCH_CACHE.get(key)
        if cached and now - cached[0] < SEARCH_CACHE_SECONDS:
            return [dict(item) for item in cached[1]]

    global _DDG_BLOCKED_UNTIL
    results: list[dict[str, str]] = []
    errors: list[str] = []

    if now >= _DDG_BLOCKED_UNTIL:
        try:
            results = _search_duckduckgo(query, limit)
        except SearchBlocked:
            note_duckduckgo_blocked(90)
            errors.append("DuckDuckGo rate-limited the search")
        except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
            errors.append(f"DuckDuckGo: {str(exc)[:120]}")
    else:
        errors.append("DuckDuckGo temporarily rate-limited")

    if not results and option_research.network_limited():
        try:
            option_research.check_deadline()
            results = _search_duckduckgo_browser(query, limit)
        except Exception as exc:
            # The optional driver may be missing, unavailable, or challenged.
            # A failed browser search still leaves the bounded RSS fallback.
            errors.append(f"DuckDuckGo browser: {str(exc)[:120]}")

    if not results:
        # A bounded logical query gets one RSS fallback, including the first
        # fresh DDG failure/empty response. Keep all work in the same deadline.
        providers = (_search_bing_rss,) if option_research.network_limited() else (_search_bing, _search_bing_rss)
        for provider in providers:
            try:
                option_research.check_deadline()
                results = provider(query, limit)
            except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
                errors.append(f"{getattr(provider, '__name__', type(provider).__name__)}: {str(exc)[:120]}")
            if results:
                break

    if not results and errors:
        # Returning the explanation is more useful than an empty list, but keep
        # the public function's list contract and let callers report no results.
        pass
    # An outage or bot challenge is not a fifteen-minute negative search result.
    if results or not errors:
        with _SEARCH_LOCK:
            _SEARCH_CACHE[key] = (time.monotonic(), [dict(item) for item in results])
    return results


# ---------------------------------------------------------------------------
# Product-page parsing
# ---------------------------------------------------------------------------


class _ProductPageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title_parts: list[str] = []
        self.h1_parts: list[str] = []
        self.in_title = False
        self.in_h1 = False
        self.script_type = ""
        self.script_parts: list[str] = []
        self.jsonld: list[object] = []
        self.canonical_urls: list[str] = []
        self.image_candidates: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.lower(): value or "" for key, value in attrs}
        if tag == "meta":
            key = (values.get("property") or values.get("name") or values.get("itemprop") or "").lower()
            if key and values.get("content"):
                self.meta[key] = values["content"].strip()
        elif tag == 'link' and 'canonical' in values.get('rel', '').lower().split() and values.get('href'):
            self.canonical_urls.append(values['href'].strip())
        elif tag == "img":
            marker = " ".join((values.get("itemprop", ""), values.get("id", ""),
                               values.get("class", ""), values.get("role", ""))).lower()
            product_like = (
                ("itemprop" in values and "image" in values.get("itemprop", "").lower())
                or bool(re.search(r"\b(?:landingimage|main[-_]?image|product[-_]?image|primary[-_]?image|"
                                  r"hero[-_]?image|pdp[-_]?image|gallery[-_]?image|feature[-_]?image)\b", marker))
                or ("product" in marker and "image" in marker)
                or ("gallery" in marker and "image" in marker)
            )
            if product_like:
                candidate = (values.get("data-old-hires") or values.get("data-zoom-image")
                             or values.get("data-src") or values.get("src") or "")
                if not candidate:
                    srcset = values.get("srcset") or values.get("data-srcset") or ""
                    candidate = srcset.split(",")[0].strip().split(" ")[0] if srcset.strip() else ""
                if candidate:
                    self.image_candidates.append(candidate)
        elif tag == "title":
            self.in_title = True
        elif tag == "h1":
            self.in_h1 = True
        elif tag == "script" and "ld+json" in values.get("type", "").lower():
            self.script_type = "ld+json"
            self.script_parts = []

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        if self.in_h1:
            self.h1_parts.append(data)
        if self.script_type:
            self.script_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        elif tag == "h1":
            self.in_h1 = False
        elif tag == "script" and self.script_type:
            try:
                self.jsonld.append(json.loads("".join(self.script_parts)))
            except (json.JSONDecodeError, TypeError):
                pass
            self.script_type = ""
            self.script_parts = []


def _walk_dicts(value: object):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def _format_price(value: object, currency: str = "USD") -> str | None:
    if value is None:
        return None
    try:
        number = Decimal(str(value).replace(",", "").replace("$", "").strip())
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number <= 0:
        return None
    if currency.upper() == "USD":
        return f"${number:,.2f} USD"
    return f"{currency.upper()} {number:,.2f}"


def _price_number(value: object) -> float | None:
    if value is None:
        return None
    try:
        number = float(str(value).replace(",", "").replace("$", "").strip())
    except ValueError:
        return None
    return number if number > 0 else None


def _image_url(value: object, base_url: str = "") -> str:
    """Normalize an image value (string, list or schema ImageObject) to an HTTP(S) URL."""
    if isinstance(value, dict):
        for key in ("url", "contentUrl", "url_570xN", "url_fullxfull", "primary_image",
                    "primaryImage", "mainImage", "image", "images", "allImages",
                    "thumbnailUrl", "@id", "src"):
            if value.get(key):
                found = _image_url(value[key], base_url)
                if found:
                    return found
        return ""
    if isinstance(value, (list, tuple)):
        for item in value:
            found = _image_url(item, base_url)
            if found:
                return found
        return ""
    if not isinstance(value, str):
        return ""
    text = html.unescape(value).strip()
    if not text:
        return ""
    text = text.split()[0] if re.search(r"\s", text) else text
    if text.startswith("//"):
        text = "https:" + text
    lowered = text.lower()
    if lowered.startswith(("data:", "javascript:", "blob:")):
        return ""
    if base_url and not re.match(r"https?://", text, re.I):
        try:
            text = urllib.parse.urljoin(base_url, text)
        except ValueError:
            return ""
    if not re.match(r"https?://", text, re.I) or len(text) > 2000:
        return ""
    return text


def _image_from_payload(payload: object) -> str:
    """Pick the primary image from a merchant JSON payload."""
    for node in _walk_dicts(payload):
        for key in ("primary_image_url", "primaryImage", "primary_image", "main_image_url",
                    "large_image_url", "image_url", "url_570xN", "url_fullxfull",
                    "imageInfo", "allImages", "images", "image", "thumbnailUrl"):
            value = node.get(key)
            if value:
                found = _image_url(value)
                if found:
                    return found
    return _image_url(payload.get("image") if isinstance(payload, dict) else None)


def _document_image(document: str, base_url: str = "") -> str:
    """Read the main product image from raw merchant HTML (Amazon-friendly)."""
    if not document:
        return ""
    patterns = (
        r'<meta[^>]+property=["\']og:image(?::secure_url|:url)?["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image(?::secure_url|:url)?["\']',
        r'"hiRes"\s*:\s*"([^"]+)"',
        r'"zoomImageUrl"\s*:\s*"([^"]+)"',
        r'id=["\']landingImage["\'][^>]*data-old-hires=["\']([^"\']+)',
        r'data-old-hires=["\']([^"\']+)["\'][^>]*id=["\']landingImage["\']',
        r'id=["\']landingImage["\'][^>]*src=["\']([^"\']+)',
    )
    for pattern in patterns:
        match = re.search(pattern, document, re.I | re.S)
        if match:
            found = _image_url(match.group(1), base_url)
            if found:
                return found
    return ""


def _product_image(parser: _ProductPageParser, meta: dict[str, str], primary: dict | None,
                   data: dict | None = None, base_url: str = "", document: str = "") -> str:
    candidates: list[object] = []
    if isinstance(primary, dict):
        candidates.append(primary.get("image"))
    if isinstance(data, dict):
        candidates.append(data.get("image"))
    candidates.append(meta.get("image"))
    candidates.extend(getattr(parser, "image_candidates", [])[:3])
    for value in candidates:
        found = _image_url(value, base_url)
        if found:
            return found
    return _document_image(document, base_url) if document else ""


def _availability(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    tail = value.rstrip("/").rsplit("/", 1)[-1].lower()
    if "instock" in tail or tail in {"limitedavailability", "onlineonly"}:
        return "In stock (page data)"
    if "outofstock" in tail or "soldout" in tail:
        return "Out of stock (page data)"
    if "preorder" in tail:
        return "Pre-order (page data)"
    return "Availability shown on page; status unclear"


def _condition(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    tail = value.rstrip("/").rsplit("/", 1)[-1].lower()
    if "used" in tail:
        return "Used"
    if "refurbished" in tail:
        return "Refurbished"
    if "new" in tail:
        return "New"
    return None


_INVALID_TITLE_RE = re.compile(
    r"\b(?:robot or human|robot check|are you a robot|captcha|error page|access denied|"
    r"access to this page has been denied|forbidden|page not found|not found|pardon our interruption|"
    r"something went wrong on our end|please enable js|enable javascript|verify you are human|"
    r"just a moment|attention required|quick verification|request unsuccessful|unusual traffic|"
    r"press (?:&|and) hold)\b",
    re.IGNORECASE,
)
_BARE_DOMAIN_RE = re.compile(r"(?:www\.)?[a-z0-9-]+\.(?:com|net|org|co|shop|store)", re.IGNORECASE)


def _valid_page_title(value: object) -> str:
    """Return a usable product title, never a bot-wall or error placeholder."""
    title = " ".join(str(value or "").split())
    if not title or len(title) > 500:
        return ""
    if _INVALID_TITLE_RE.search(title):
        return ""
    lowered = title.lower().rstrip("/")
    if lowered in {"amazon.com", "walmart.com", "target.com", "ebay.com", "etsy.com"}:
        return ""
    if _BARE_DOMAIN_RE.fullmatch(lowered):
        return ""
    return title


def _clean_title(value: str) -> str:
    title = " ".join(html.unescape(value).split())
    title = re.sub(r"^Amazon\.com\s*[:\-]\s*", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s*[:\-]\s*(?:Beauty|Health|Home|Electronics|Tools|Camera|Sports).*$", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s*-\s*(?:Walmart|Target|eBay|Etsy|B&H Photo Video)\.com?\s*$", "", title, flags=re.IGNORECASE)
    return _valid_page_title(title)


def _product_id(title: str, url: str) -> str:
    for candidate in (title, urllib.parse.urlsplit(url).path):
        cleaned = re.sub(r"[^a-z0-9]+", " ", candidate.lower()).strip()
        if cleaned:
            return cleaned[:80]
    return url


def _extract_jsonld(page: _ProductPageParser, page_title: str, page_url: str = '', *, primary_product: dict | None = None,
                    requested_url: str | None = None) -> dict:
    requested_url = requested_url or page_url
    product = primary_product if primary_product is not None else _select_primary_product(page, page_title, page_url, requested_url=requested_url)
    if product is None:
        selection = getattr(page, 'price_selection', {})
        variant_unknown = bool(_listing_variants(requested_url))
        return {'price_status': selection.get('status', 'unverified'),
                'price_reason': selection.get('reason') or 'No primary product price was established.',
                '_meta_fallback_allowed': not variant_unknown and selection.get('status') == 'unverified'}
    base = {'title': str(product.get('name') or ''), 'identifiers': _extract_identifiers('', product),
            'image': _image_url(product.get('image'), page_url),
            **_primary_product_fields(product), 'price_status': 'unverified',
            'price_reason': 'The matching Product does not expose a concrete fixed price.',
            '_meta_fallback_allowed': not bool(_listing_variants(requested_url))}
    contexts = _price_context_urls(page, page_url)
    def same_base(left, right):
        clean = lambda url: urllib.parse.urlunsplit((*urllib.parse.urlsplit(url)[:3], '', ''))
        return _same_listing_url(clean(left), clean(right))
    def offer_url_matches(candidate: str) -> bool:
        if not contexts:
            return True
        resolved = urllib.parse.urljoin(page_url, candidate)
        if any(same_base(resolved, context) for context in contexts):
            return True
        # Denon-style new-SKU pages publish the Offer under the canonical
        # product filename (300609-01-00-101.html) while the requested URL
        # ends in 300609-new.html. Accept only a same-directory sibling whose
        # product-code token is shared with this page's URL/canonical.
        return _same_product_family_url(resolved, contexts)
    raw_offers = list(_as_list(product.get('offers')))
    # Some schema graphs point from Offer.itemOffered to the Product instead of
    # nesting the Offer in Product.offers. Only that explicit relationship counts.
    for node in (item for root in page.jsonld for item in _walk_dicts(root)):
        if 'offer' in _schema_types(node.get('@type')) and node.get('itemOffered'):
            offered = _jsonld_reference(page, node['itemOffered'], page_url)
            if offered is product:
                raw_offers.append(node)
    offers, rejected, unresolved = [], [], []
    offer_skus = []
    selected_variant = _variant_selection(product, requested_url)
    for raw_offer in raw_offers:
        offer = _jsonld_reference(page, raw_offer, page_url)
        if offer is None:
            unresolved.append('The Product Offer reference could not be resolved uniquely.')
            continue
        if 'aggregateoffer' in _schema_types(offer.get('@type')):
            rejected.append('An aggregate/minimum variant price is not a selected purchasable Offer.')
            continue
        if any(offer.get(field) for field in ('billingDuration', 'billingIncrement', 'referenceQuantity')):
            rejected.append('A billing/unit quote is not an established full item purchase price.')
            continue
        mismatch = _product_mismatch_reason(product, offer)
        if mismatch:
            rejected.append(mismatch)
            continue
        if offer.get('url') and contexts and not offer_url_matches(str(offer['url'])):
            rejected.append('The Offer URL points to a different product listing.')
            continue
        offered = None
        if offer.get('itemOffered') is not None:
            offered = _jsonld_reference(page, offer['itemOffered'], page_url)
            if offered is None:
                unresolved.append('Offer.itemOffered did not resolve to an identified product.')
                continue
            mismatch = _product_mismatch_reason(product, offered)
            if mismatch:
                rejected.append(mismatch)
                continue
            if offered.get('url') and contexts and not offer_url_matches(str(offered['url'])):
                rejected.append('Offer.itemOffered identifies another listing URL.')
                continue
        offer_variant = _variant_selection(offer, requested_url)
        offered_variant = _variant_selection(offered, requested_url) if offered is not None else None
        if offer_variant is False or offered_variant is False:
            rejected.append('The Offer identifies a different requested variant.')
            continue
        if _listing_variants(requested_url) and not any(value is True for value in (selected_variant, offer_variant, offered_variant)):
            unresolved.append('The requested variant selector is not established by this Product/Offer.')
            continue
        currency = str(offer.get('priceCurrency') or '').strip().upper()
        raw = offer.get('price')
        formatted, number = _format_price(raw, currency) if currency else None, _price_number(raw)
        if not formatted or number is None:
            continue
        record = {'price': formatted, 'price_value': f'{number:.2f}', 'currency': currency,
                  'availability': _availability(offer.get('availability')) or '',
                  'condition': _condition(offer.get('itemCondition')) or ''}
        offers.append(record)
        offer_skus.append(_jsonld_scalar(offer.get('sku') or offer.get('mpn') or offer.get('model')).lower())
    distinct = {tuple(sorted(offer.items())): offer for offer in offers}
    if len(distinct) == 1:
        return {**base, **next(iter(distinct.values())), 'price_status': 'verified',
                'price_reason': 'Matched the requested primary Product and one compatible fixed-price Offer.',
                '_meta_fallback_allowed': False}
    if len(distinct) > 1:
        # A Product can publish one Offer per variant (e.g. SmallRig). When the
        # primary Product carries a SKU/MPN/model, an Offer carrying that exact
        # identifier is the selected variant; leave genuinely ambiguous offers
        # unpriced rather than guessing the cheapest.
        product_ids = {_jsonld_scalar(product.get(key)).lower()
                       for key in ('sku', 'mpn', 'model', 'productID') if _jsonld_scalar(product.get(key))}
        matched = [offer for offer, sku in zip(offers, offer_skus) if sku and sku in product_ids]
        matched_distinct = {tuple(sorted(offer.items())): offer for offer in matched}
        if len(matched_distinct) == 1:
            return {**base, **next(iter(matched_distinct.values())), 'price_status': 'verified',
                    'price_reason': "Matched the requested primary Product's SKU-identified fixed-price Offer.",
                    '_meta_fallback_allowed': False}
        return {**base, 'price_status': 'ambiguous', 'price_reason': 'Multiple compatible Offers have different prices or stock states; no single selected price is established.', '_meta_fallback_allowed': False}
    if rejected:
        return {**base, 'price_status': 'rejected', 'price_reason': rejected[0], '_meta_fallback_allowed': False}
    if unresolved:
        return {**base, 'price_reason': unresolved[0], '_meta_fallback_allowed': False}
    return base


def _extract_meta(page: _ProductPageParser, base_url: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    for key in ("og:image:secure_url", "og:image:url", "og:image", "twitter:image",
                "twitter:image:src", "image"):
        image = _image_url(page.meta.get(key), base_url)
        if image:
            result["image"] = image
            break
    raw_price = (
        page.meta.get("product:price:amount")
        or page.meta.get("og:price:amount")
        or page.meta.get("product:price")
    )
    currency = page.meta.get("product:price:currency") or page.meta.get("og:price:currency") or ""
    if raw_price and currency:
        formatted = _format_price(raw_price, currency)
        if formatted:
            result["price"] = formatted
            result["price_value"] = f"{_price_number(raw_price):.2f}"
            result["currency"] = currency.upper()
    availability = _availability(
        page.meta.get("product:availability") or page.meta.get("og:availability")
    )
    if availability:
        result["availability"] = availability
    if page.meta.get("og:title"):
        result["title"] = _clean_title(page.meta["og:title"])
    return result


def _extract_embedded_price(document: str) -> dict[str, str]:
    patterns = [
        r'"currentPrice"\s*:\s*\{[^{}]*?"price"\s*:\s*"?([\d,]+(?:\.\d{2})?)',
        r'"priceAmount"\s*:\s*([\d,]+(?:\.\d{2})?)',
        r'"displayPrice"\s*:\s*"\$([\d,]+(?:\.\d{2})?)"',
        r'"price"\s*:\s*"?(?:\$)?([\d,]+\.\d{2})"?',
    ]
    for pattern in patterns:
        match = re.search(pattern, document)
        if not match:
            continue
        formatted = _format_price(match.group(1), "USD")
        if formatted:
            return {"price": formatted, "price_value": f"{_price_number(match.group(1)):.2f}", "currency": "USD"}
    return {}


def _page_result(*, url: str, title: str = '', price: str = '', price_value: str = '', currency: str = '',
                 availability: str = '', condition: str = '', source: str = '', error: str = '',
                 identifiers: str = '', verification_state: str = 'unknown', evidence_url: str = '',
                 observed_at: str = '', brand: str = '', variants: dict | None = None,
                 category: str = '', product_type: str = '', price_status: str | None = None,
                 price_reason: str = '', image: str = '') -> dict:
    if verification_state not in {'merchant', 'reader', 'lead', 'unknown'}:
        verification_state = 'unknown'
    if price_status not in {'verified', 'rejected', 'ambiguous', 'unverified'}:
        price_status = 'verified' if verification_state in {'merchant', 'reader'} and price and _format_price(price_value, currency or '') else 'unverified'
    if price_status in {'rejected', 'ambiguous'}:
        price, price_value, verification_state = '', '', 'unknown'
    if not price_reason:
        price_reason = ('Matched merchant price.' if verification_state == 'merchant'
                        else 'Matched merchant page text price.' if verification_state == 'reader'
                        else 'No merchant-verified price is established.') if price_status == 'verified' else 'No merchant-verified price is established.'
    if price_status == 'verified':
        stock = availability.lower()
        if any(marker in stock for marker in ('out of stock', 'sold out', 'unavailable')):
            price_reason += ' The item is unavailable; this price is retained only as a reference.'
        elif not stock or 'unclear' in stock or 'unknown' in stock:
            price_reason += ' Stock is not confirmed.'
    return {'url': url, 'title': _clean_title(title), 'price': price, 'price_value': price_value,
            'currency': currency, 'availability': availability, 'condition': condition,
            'source': source, 'error': error, 'identifiers': identifiers, 'image': _image_url(image),
            'brand': brand, 'variants': dict(variants or {}), 'category': category, 'product_type': product_type,
            'price_status': price_status, 'price_reason': price_reason,
            'verification_state': verification_state, 'evidence_url': evidence_url or url,
            'observed_at': observed_at or time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}


_IDENTIFIER_PATTERNS: tuple[tuple[str, str], ...] = (
    ("gtin13", r'"gtin13"\s*:\s*"(\d{8,14})"'),
    ("gtin12", r'"gtin12"\s*:\s*"(\d{8,14})"'),
    ("gtin", r'"gtin"\s*:\s*"(\d{8,14})"'),
    ("upc", r'"(?:upc|UPC)"\s*:\s*"?([0-9A-Za-z-]{6,20})"?'),
    ("ean", r'"(?:ean|EAN)"\s*:\s*"?([0-9A-Za-z-]{6,20})"?'),
    ("isbn", r'"(?:isbn|ISBN)"\s*:\s*"?([0-9Xx-]{10,17})"?'),
    ("mpn", r'"(?:mpn|MPN)"\s*:\s*"([^"]{2,60})"'),
    ("sku", r'"(?:sku|SKU)"\s*:\s*"([^"]{2,60})"'),
    ("productID", r'"productID"\s*:\s*"([^"]{4,40})"'),
)


def _extract_identifiers(document: str, primary_product: dict | None = None) -> str:
    """Read identifiers from the selected primary Product, never recommendation HTML."""
    if not isinstance(primary_product, dict):
        return ''
    found = []
    for name in ('gtin13', 'gtin12', 'gtin14', 'gtin8', 'gtin', 'upc', 'ean', 'isbn', 'mpn', 'model', 'sku', 'productID'):
        value = _jsonld_scalar(primary_product.get(name))
        if not value or value.lower() in {'unknown', 'none', 'n/a'}:
            continue
        found.append(f'{name.upper()}:{value[:80]}')
        if len(found) >= 4:
            break
    return ', '.join(found)



def _extract_visible_price(document: str) -> dict[str, str]:
    """Conservative last-resort read of an explicit visible/structured price.

    Only used when the page has no primary Product price; old/struck-through,
    shipping, installment, per-unit, and coupon amounts are ignored.
    """
    patterns = [
        r'<meta[^>]+itemprop=["\']price["\'][^>]+content=["\']\s*(?:USD\s*)?\$?\s*([\d,]+\.\d{2})',
        r'<meta[^>]+content=["\']\s*(?:USD\s*)?\$?\s*([\d,]+\.\d{2})\s*["\'][^>]+itemprop=["\']price["\']',
        r'itemprop=["\']price["\'][^>]*>\s*(?:USD\s*)?\$\s*([\d,]+\.\d{2})',
        r'<[^>]+data-price=["\']\s*([\d,]+\.\d{2})\s*["\']',
    ]
    for pattern in patterns:
        match = re.search(pattern, document, re.IGNORECASE)
        if match:
            return {"price": _format_price(match.group(1), "USD") or "",
                    "price_value": f"{_price_number(match.group(1)):.2f}", "currency": "USD"}
    blocked = re.compile(r'line-through|strikethrough|\b(?:old|was|compare|save|shipping|installment|unit|total|coupon|tax|discount)\b|per[-_ ]', re.I)
    for match in re.finditer(r'<(p|span|div|strong|b)([^>]*)>\s*(?:USD\s*)?\$\s*([\d,]+\.\d{2})\s*</\1>', document, re.I):
        attrs = match.group(2)
        if blocked.search(attrs):
            continue
        formatted = _format_price(match.group(3), "USD")
        if formatted:
            return {"price": formatted, "price_value": f"{_price_number(match.group(3)):.2f}", "currency": "USD"}
    return {}

_VARIANT_PRICE_BLOCKED_RE = re.compile(
    r"(?:old|was|compare|strike|strikethrough|line-?through|save|msrp|list-price|regular|unit|per[-_ ]|"
    r"installment|shipping|promo|coupon|accessor|alsolike|recommend|related)",
    re.IGNORECASE,
)


def _price_from_variant_region(fragment: str) -> str:
    if not fragment:
        return ""
    for match in re.finditer(
        r"<([a-zA-Z][\w:-]*)([^>]*(?:class|id)\s*=\s*[\"'][^\"']*price[^\"']*[\"'][^>]*)>(.{0,300}?)</\1>",
        fragment,
        re.S | re.IGNORECASE,
    ):
        attrs, inner = match.group(2), match.group(3)
        if _VARIANT_PRICE_BLOCKED_RE.search(attrs):
            continue
        text = _strip_tags(inner) or attrs
        price_match = re.search(r"\$\s*([\d,]+)\s*\.\s*(\d{2})", text)
        if not price_match:
            price_match = re.search(r"\$\s*([\d,]+)\s*\.\s*(\d{2})", attrs)
        if price_match:
            value = _price_number(f"{price_match.group(1).replace(',', '')}.{price_match.group(2)}")
            if value:
                return f"{value:.2f}"
    for pattern in (
        r'(?:data-price|data-product-price|data-price-amount)\s*=\s*["\']\s*(?:USD\s*)?\$?\s*([\d,]+(?:\.\d{2})?)\s*["\']',
        r'itemprop=["\']price["\'][^>]*content=["\']\s*(?:USD\s*)?\$?\s*([\d,]+(?:\.\d{2})?)\s*["\']',
        r'content=["\']\s*(?:USD\s*)?\$?\s*([\d,]+(?:\.\d{2})?)\s*["\'][^>]*itemprop=["\']price["\']',
    ):
        match = re.search(pattern, fragment, re.IGNORECASE)
        if match:
            value = _price_number(match.group(1))
            if value:
                return f"{value:.2f}"
    return ""


def _extract_variant_price(document: str, requested_url: str) -> dict[str, str]:
    """Read the displayed price bound to the requested SKU/variant on a page.

    Some merchants publish a generic Product price in JSON-LD while the
    selected SKU's real price appears in a SKU-labelled product section. Only
    an element that explicitly carries the requested selector value is
    considered, and strikethrough/compare/unit/installment prices are ignored.
    """
    requested = _listing_variants(requested_url)
    if not requested or not document:
        return {}
    for selector in ("sku", "variant", "size", "color", "capacity", "storage"):
        value = requested.get(selector)
        if not value:
            continue
        attr = re.escape(value)
        marker_re = re.compile(
            r"<[^>]+(?:data-(?:sku|variant(?:-id)?|product-sku|item-sku|variation(?:-id)?|option-sku)"
            r"|aria-label|value)\s*=\s*[\"']" + attr + r"[\"'][^>]*>",
            re.IGNORECASE,
        )
        found_prices: set[str] = set()
        for match in marker_re.finditer(document):
            region = document[match.end(): match.end() + 2500]
            next_marker = re.search(
                r"<[^>]+data-(?:sku|variant(?:-id)?|variation(?:-id)?)\s*=\s*[\"'](?!" + attr + r"[\"'])",
                region,
                re.IGNORECASE,
            )
            if next_marker:
                region = region[:next_marker.start()]
            price = _price_from_variant_region(match.group(0) + region)
            if price:
                found_prices.add(price)
        if len(found_prices) == 1:
            price_value = next(iter(found_prices))
            return {"price": _format_price(price_value, "USD") or "",
                    "price_value": price_value, "currency": "USD"}
    return {}


def _fetch_generic_page(url: str) -> dict[str, str]:
    final_url, document = _open_document(url, timeout=28)
    return _parse_generic_document(url, final_url, document)


def _parse_generic_document(url: str, final_url: str, document: str) -> dict[str, str]:
    if not document.strip():
        return _page_result(url=final_url, error='The page returned no HTML content.')
    parser = _ProductPageParser()
    parser.feed(document)
    parser.close()
    meta = _extract_meta(parser, final_url)
    raw_title = (meta.get('title') or parser.meta.get('twitter:title')
                 or ' '.join(' '.join(parser.title_parts).split()))
    title = _clean_title(raw_title)
    h1 = ' '.join(' '.join(parser.h1_parts).split())
    clean_h1 = _clean_title(h1)
    if clean_h1 and (not title or len(title) > 140 or re.search(r'\b(?:navigation|account|cart|chevron)\b', title, re.IGNORECASE)):
        title = clean_h1
    if not title:
        names = []
        for root in parser.jsonld:
            for node in _walk_dicts(root):
                if 'product' in _schema_types(node.get('@type')):
                    candidate = _clean_title(node.get('name') or '')
                    if candidate:
                        names.append(candidate)
        names = list(dict.fromkeys(names))
        if len(names) == 1:
            title = names[0]
    primary = _select_primary_product(parser, title, final_url, requested_url=url)
    data = _extract_jsonld(parser, title, final_url, primary_product=primary, requested_url=url)
    if not title:
        title = _clean_title(data.get('title') or meta.get('og:title') or '')
    source = 'Retailer primary-product JSON-LD'
    fallback_price = {}
    fallback_source = ''
    variant_price = {}
    if (_listing_variants(url) and not data.get('price')
            and data.get('price_status') not in {'rejected', 'ambiguous'}):
        variant_price = _extract_variant_price(document, url)
        if variant_price:
            data = {**data, **variant_price, 'price_status': 'verified',
                    'price_reason': 'Matched the requested SKU/variant element and its displayed product price.'}
            source = 'Merchant variant product price'
    if title and not data.get('price') and meta.get('price') and data.get('_meta_fallback_allowed'):
        # Explicit page metadata is preferable to arbitrary embedded JSON prices.
        data = {**data, **{key: meta[key] for key in ('price', 'price_value', 'currency') if key in meta}}
        data['price_status'] = 'verified'
        data['price_reason'] = 'Matched primary-page price metadata; no conflicting structured product or selected variant was found.'
        source = 'Retailer primary-page price metadata'
    if not data.get('price') and data.get('price_status') == 'unverified' and primary is None:
        # No structured Product: a page that explicitly marks/sets a visible USD
        # price may be used, while rejected/ambiguous structured data is never rescued.
        fallback_price = _extract_visible_price(document) or _extract_embedded_price(document)
        if fallback_price:
            fallback_source = 'Merchant visible price'
    availability = data.get('availability') or meta.get('availability', '')
    value = data.get('price', '') or fallback_price.get('price', '')
    return _page_result(url=final_url, title=title or _clean_title(data.get('title', '')),
                        image=_product_image(parser, meta, primary, data, final_url, document),
                        price=value, price_value=data.get('price_value', '') or fallback_price.get('price_value', ''),
                        currency=data.get('currency', '') or fallback_price.get('currency', ''), availability=availability,
                        condition=data.get('condition', ''), identifiers=_extract_identifiers('', primary),
                        **_primary_product_fields(primary),
                        source=source if data.get('price') else fallback_source or 'Retailer page',
                        price_status=(data.get('price_status', 'unverified') if data.get('price')
                                      else 'verified' if fallback_price else data.get('price_status', 'unverified')),
                        price_reason=(data.get('price_reason', '') if data.get('price')
                                      else 'Matched an explicit visible price on the merchant page.' if fallback_price
                                      else data.get('price_reason', '')),
                        verification_state='merchant' if value else 'unknown')


TARGET_SEO_USER_AGENT = (
    "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
)


def _fetch_target_seo_page(url: str) -> dict[str, str]:
    """Read the crawler-rendered Target product page that carries JSON-LD price.

    Target's RedSky pricing API is protected by PerimeterX and can return HTTP
    435 for ordinary requests, while the public product page still serves its
    SEO-rendered Product/Offer structured data (title, price, availability) to
    a crawler user agent. This is a read-only fallback after the API route.
    """
    _require_public_product_url(url)
    if not _host_matches(urllib.parse.urlsplit(url).hostname or "", "target.com"):
        raise ValueError("Not a Target product URL.")
    if not re.search(r"/A-\d+", urllib.parse.urlsplit(url).path):
        raise ValueError("Could not find a Target TCIN in the URL.")
    _throttle("target-seo-page", 1.0)
    final_url, body, charset = _open_public_url(
        url,
        timeout=24,
        limit=2_500_000,
        headers={**BROWSER_HEADERS, "User-Agent": TARGET_SEO_USER_AGENT},
    )
    if not body or len(body) < 20_000:
        raise ValueError("Target returned an empty or bot-check page.")
    document = _decode(body, charset)
    if _document_challenged(document, final_url):
        raise ValueError("Target served a bot challenge instead of product data.")
    result = _parse_generic_document(url, final_url, document)
    if not result.get("price"):
        raise ValueError("Target product page did not expose a verified price.")
    return result


def _reader_embedded_json(text: str) -> dict:
    marker = "Markdown Content:"
    index = text.find(marker)
    raw = text[index + len(marker):].strip() if index >= 0 else text.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    if not raw.startswith("{"):
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            raw = raw[start:end + 1]
    payload = json.loads(raw, strict=False)
    if not isinstance(payload, dict):
        raise ValueError("Expected a JSON object.")
    return payload


def _target_api_json(url: str, *, timeout: int, limit: int, attempts: int = 3,
                     allow_reader: bool = False) -> dict:
    """Call a RedSky endpoint, backing off when HUMAN/PX returns HTTP 435.

    When the direct API is blocked, optionally fall back to the same RedSky
    URL through Jina Reader, whose egress is often not blocked by Target's
    bot wall. The returned payload is the merchant API's own JSON.
    """
    attempts = 1 if option_research.network_limited() else max(1, attempts)
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://www.target.com",
        "Referer": "https://www.target.com/",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
    }
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            _, body, charset = _open_public_url(
                url, timeout=timeout, limit=limit, headers=headers,
                content_types={"application/json", "text/json", "text/plain"},
            )
            payload = json.loads(_decode(body, charset))
            if isinstance(payload, dict) and "data" in payload:
                return payload
            last_error = ValueError("Target pricing API returned an unexpected response.")
            break
        except urllib.error.HTTPError as exc:
            last_error = exc
            # HTTP 435 is PerimeterX denying this client; an immediate retry
            # will not clear it, so let the caller try the page fallback.
            if exc.code not in {429, 500, 502, 503, 504} or attempt >= attempts - 1:
                break
            retry_after = (exc.headers.get("Retry-After") or "").strip() if exc.headers else ""
            try:
                delay = float(retry_after)
            except ValueError:
                delay = 1.5 * (attempt + 1) + 0.5
            option_research.bounded_sleep(min(delay, 6.0))
        except (OSError, urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt >= attempts - 1:
                break
            option_research.bounded_sleep(min(1.5 * (attempt + 1), 6.0))
    if allow_reader and not option_research.network_limited():
        for attempt in range(2):
            try:
                option_research.check_deadline()
                _, body, charset = _open_public_url(
                    "https://r.jina.ai/" + url,
                    timeout=min(40, timeout + 20), limit=max(limit, 2_000_000),
                    headers=READER_HEADERS,
                    content_types={"text/plain", "text/markdown", "text/x-markdown"},
                )
                payload = _reader_embedded_json(_decode(body, charset))
                if "data" in payload:
                    return payload
                raise ValueError("Target pricing API returned an unexpected response.")
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code in {401, 403, 404}:
                    break
                if attempt == 0:
                    option_research.bounded_sleep(1.5)
            except (OSError, urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt == 0:
                    option_research.bounded_sleep(1.5)
    raise last_error if last_error is not None else ValueError("Target pricing API did not respond.")


def _target_store(zipcode: str) -> str:
    zipcode = (zipcode or "").strip()
    if not re.fullmatch(r"\d{5}", zipcode):
        return TARGET_DEFAULT_STORE
    with _PAGE_LOCK:
        cached = _TARGET_STORES.get(zipcode)
    if cached:
        return cached
    url = "https://redsky.target.com/redsky_aggregations/v1/web/nearby_stores_v1?" + urllib.parse.urlencode(
        {"key": TARGET_REDSKY_KEY, "limit": "1", "within": "50", "unit": "miles", "place": zipcode,
         "channel": "WEB", "page": "/s"}
    )
    try:
        payload = _target_api_json(url, timeout=12, limit=500_000, attempts=2)
        store = payload["data"]["nearby_stores"]["stores"][0]["store_id"]
        if store:
            with _PAGE_LOCK:
                _TARGET_STORES[zipcode] = str(store)
            return str(store)
    except (OSError, urllib.error.URLError, TimeoutError, ValueError, KeyError, IndexError, TypeError):
        pass
    return TARGET_DEFAULT_STORE


def _fetch_target_page(url: str, zipcode: str) -> dict[str, str]:
    _require_public_product_url(url)
    if not _host_matches(urllib.parse.urlsplit(url).hostname or "", "target.com"):
        raise ValueError("Not a Target product URL.")
    match = re.search(r"/A-(\d+)", urllib.parse.urlsplit(url).path)
    if not match:
        raise ValueError("Could not find a Target TCIN in the URL.")
    tcin = match.group(1)
    store = _target_store(zipcode)
    visitor = uuid.uuid4().hex.upper()
    pdp_url = "https://redsky.target.com/redsky_aggregations/v1/web/pdp_client_v1?" + urllib.parse.urlencode(
        {
            "key": TARGET_REDSKY_KEY,
            "tcin": tcin,
            "store_id": store,
            "pricing_store_id": store,
            "has_pricing_store_id": "true",
            "has_financing_options": "true",
            "include_obfuscation": "true",
            "channel": "WEB",
            "page": f"/p/A-{tcin}",
            "visitor_id": visitor,
        }
    )
    payload = _target_api_json(pdp_url, timeout=18, limit=2_000_000, attempts=2, allow_reader=True)
    product = payload.get("data", {}).get("product", {})
    if not isinstance(product, dict):
        product = {}
    # A child TCIN can return its parent Product with a price range; select the
    # child's own price when present.
    priced = product
    for child in product.get("children") or []:
        if isinstance(child, dict) and str(child.get("tcin") or "") == tcin:
            priced = child
            break
    item = (priced.get("item") if isinstance(priced.get("item"), dict) else product.get("item", {}))
    description = item.get("product_description", {}) if isinstance(item, dict) else {}
    title = _strip_tags(str(description.get("title") or ""))
    price_info = priced.get("price") if isinstance(priced.get("price"), dict) else {}
    if not price_info and isinstance(product.get("price"), dict):
        price_info = product["price"]
    price = str(price_info.get("formatted_current_price") or "")
    price_value = price_info.get("current_retail")
    if not price and price_value is not None:
        price = _format_price(price_value) or ""
    if not price_value and price:
        price_value = _price_number(price)

    availability = ""
    try:
        fulfillment_url = "https://redsky.target.com/redsky_aggregations/v1/web/product_fulfillment_v1?" + urllib.parse.urlencode(
            {"key": TARGET_REDSKY_KEY, "tcin": tcin, "store_id": store, "zip": zipcode or "",
             "scheduled_delivery_store_id": store, "channel": "WEB", "page": f"/p/A-{tcin}"}
        )
        fulfillment = (
            _target_api_json(fulfillment_url, timeout=12, limit=1_000_000, attempts=2)
            .get("data", {})
            .get("product", {})
            .get("fulfillment", {})
        )
        shipping = fulfillment.get("shipping_options", {}) if isinstance(fulfillment, dict) else {}
        if fulfillment.get("sold_out") or fulfillment.get("is_out_of_stock_in_all_store_locations"):
            availability = "Out of stock (page data)"
        elif str(shipping.get("availability_status", "")).upper() == "IN_STOCK":
            availability = "In stock for shipping (page data)"
        elif str(shipping.get("availability_status", "")).upper() in {"OUT_OF_STOCK", "UNAVAILABLE"}:
            availability = "Out of stock for shipping (page data)"
    except (OSError, urllib.error.URLError, TimeoutError, ValueError, KeyError, TypeError):
        pass

    return _page_result(
        url=url,
        title=title,
        price=price,
        price_value=f"{float(price_value):.2f}" if price_value not in (None, "") else "",
        currency="USD",
        availability=availability,
        image=_image_from_payload(product),
        source="Target product API",
        verification_state="merchant" if _format_price(price_value) else "unknown",
    )


def _fetch_walmart_page(url: str) -> dict[str, str]:
    _require_public_product_url(url)
    if not _host_matches(urllib.parse.urlsplit(url).hostname or "", "walmart.com"):
        raise ValueError("Not a Walmart product URL.")
    final_url, document = _open_document(url, timeout=30, prefer_mobile=True)
    if not document.strip():
        return _page_result(url=final_url, error="Walmart returned no HTML content.")
    match = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', document, re.S)
    if not match or _document_challenged(document, final_url):
        raise ValueError("Walmart served a bot challenge instead of product data.")
    payload = json.loads(match.group(1))
    item_id_match = re.search(r"/ip/(?:[^/]+/)?(\d+)", urllib.parse.urlsplit(url).path)
    wanted_id = item_id_match.group(1) if item_id_match else ""

    candidates: list[dict[str, object]] = []
    for value in _walk_dicts(payload):
        if "priceInfo" in value and ("usItemId" in value or "name" in value):
            candidates.append(value)
    if not candidates:
        raise ValueError("Walmart product data was empty.")
    product = next(
        (candidate for candidate in candidates if str(candidate.get("usItemId", "")) == wanted_id),
        None,
    )
    if product is None:
        raise ValueError("Walmart data did not match the requested item ID.")

    price_info = product.get("priceInfo", {}) if isinstance(product.get("priceInfo"), dict) else {}
    current = price_info.get("currentPrice", {}) if isinstance(price_info.get("currentPrice"), dict) else {}
    price_value = current.get("price")
    price = str(current.get("priceString") or current.get("priceDisplay") or "")
    if not price and price_value is not None:
        price = _format_price(price_value) or ""
    status = str(product.get("availabilityStatus") or "").upper()
    availability = {
        "IN_STOCK": "In stock (page data)",
        "OUT_OF_STOCK": "Out of stock (page data)",
        "UNAVAILABLE": "Unavailable (page data)",
    }.get(status, "")
    return _page_result(
        url=final_url,
        title=_clean_title(str(product.get("name") or "")),
        price=price,
        price_value=f"{float(price_value):.2f}" if price_value is not None else "",
        currency="USD",
        availability=availability,
        condition="Used" if product.get("isPreowned") else "",
        image=_image_from_payload(product),
        source="Walmart product data",
        identifiers=_extract_identifiers("", product),
        verification_state="merchant" if _format_price(price_value) else "unknown",
    )


_AMAZON_CHALLENGE_MARKERS = (
    "enter the characters you see below",
    "type the characters you see in this image",
    "robot check",
    "validatecaptcha",
    "opfcaptcha",
    "sorry, we just need to make sure you're not a robot",
    "to discuss automated access to amazon data",
)


def _document_title(document: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", document or "", re.S | re.IGNORECASE)
    return _strip_tags(match.group(1)) if match else ""


def _amazon_asin(url: str) -> str:
    match = re.search(r"/(?:dp|gp/(?:aw/)?d|gp/product)/([A-Z0-9]{10})", url, re.IGNORECASE)
    return match.group(1).upper() if match else ""


def _amazon_blocked(document: str, title: str = "") -> bool:
    """True when Amazon served a captcha/interstitial instead of the product page."""
    if not document or not document.strip():
        return True
    raw_title = title if title else _document_title(document)
    if raw_title and not _valid_page_title(raw_title):
        return True
    lowered = document[:40_000].lower()
    if any(marker in lowered for marker in _AMAZON_CHALLENGE_MARKERS):
        return True
    return _document_challenged(document)


def _amazon_price_fragment(document: str, pattern: str, span: int = 2_500) -> str:
    match = re.search(pattern, document, re.S | re.IGNORECASE)
    if not match:
        return ""
    return document[match.start(): match.start() + span]


def _amazon_price_text(fragment: str) -> str:
    """Read the first pay price from an Amazon HTML fragment (raw or visible text)."""
    if not fragment:
        return ""
    for candidate in (fragment, _strip_tags(fragment)):
        match = re.search(r"\$\s*([\d,]+)\s*\.\s*(\d{2})", candidate)
        if match:
            value = _price_number(f"{match.group(1).replace(',', '')}.{match.group(2)}")
            if value:
                return f"{value:.2f}"
    return ""


def _amazon_price(document: str) -> str:
    """Read the buy-box price from Amazon mobile or desktop HTML.

    Mobile pages carry the selling price in ``mobile_buybox_group_1``; newer
    desktop pages expose it as ``priceToPay`` JSON or inside the core price
    display block. Older desktop layouts use ``priceblock_*`` elements.
    """
    if not document:
        return ""
    for pattern in (
        r'"mobile_buybox_group_1"\s*:\s*\[\s*\{.{0,800}?"priceAmount"\s*:\s*([\d.]+)',
        r'"priceToPay"\s*:\s*\{.{0,600}?"amount"\s*:\s*([\d.]+)',
    ):
        match = re.search(pattern, document, re.S)
        if match:
            value = _price_number(match.group(1))
            if value:
                return f"{value:.2f}"
    for block_id in (
        "corePriceDisplay_desktop_feature_div",
        "corePrice_feature_div",
        "apex_desktop",
        "price_inside_buybox",
        "apex-pricetopay-value",
    ):
        price = _amazon_price_text(
            _amazon_price_fragment(document, rf'\bid="{re.escape(block_id)}"')
        )
        if price:
            return price
    for pattern in (
        r'id="priceblock_(?:ourprice|dealprice|saleprice)"[^>]*>',
        r'class="[^"]*a-price[^"]*priceToPay[^"]*"[^>]*>',
        r'class="[^"]*apexPriceToPay[^"]*"[^>]*>',
        r'apex-pricetopay-value[^>]*>',
    ):
        price = _amazon_price_text(_amazon_price_fragment(document, pattern))
        if price:
            return price
    match = re.search(r'"displayPrice"\s*:\s*"\$([\d,]+\.\d{2})"', document)
    if match:
        return match.group(1).replace(",", "")
    return ""


def _parse_amazon_document(url: str, document: str, *, source: str) -> dict[str, str]:
    """Parse Amazon HTML into a product page result, rejecting bot walls."""
    raw_title = _document_title(document)
    if _amazon_blocked(document, raw_title):
        raise ValueError("Amazon served a bot-check page instead of the product.")
    title = _clean_title(raw_title)
    if not title:
        raise ValueError("Amazon product title was not available.")
    price_value = _amazon_price(document)
    availability = ""
    status = re.search(
        r'primary-availability-message[^>]*>\s*([^<]+)', document, re.IGNORECASE
    )
    if status:
        availability = f"{status.group(1).strip()} (page data)"
    elif re.search(r'id="add-to-cart-button"', document) or re.search(r'name="submit.add-to-cart"', document):
        availability = "In stock (page data)"
    elif re.search(r"Currently unavailable", document, re.IGNORECASE):
        availability = "Currently unavailable (page data)"
    condition = ""
    if re.search(r"\brenewed\b", title, re.IGNORECASE):
        condition = "Renewed"
    elif re.search(r"\bused\b", title, re.IGNORECASE):
        condition = "Used"
    return _page_result(
        url=url,
        title=title,
        price=_format_price(price_value) or "" if price_value else "",
        price_value=price_value,
        currency="USD",
        availability=availability,
        condition=condition,
        source=source,
        image=_document_image(document, url),
        verification_state="merchant" if _format_price(price_value) else "unknown",
    )


def _fetch_amazon_page(url: str) -> dict[str, str]:
    _require_public_product_url(url)
    if not _host_matches(urllib.parse.urlsplit(url).hostname or "", "amazon.com"):
        raise ValueError("Not an Amazon.com product URL.")
    asin = _amazon_asin(url)
    if not asin:
        raise ValueError("Could not find an Amazon ASIN in the URL.")
    mobile_url = f"https://www.amazon.com/gp/aw/d/{asin}"
    _throttle("amazon-page", 2.0)
    errors: list[str] = []
    result_without_price: dict[str, str] | None = None

    if _browser_enabled():
        try:
            page = _browser.fetch_html(mobile_url, timeout=option_research.remaining_timeout(32))
            candidate = str(page.get("html") or "")
            candidate_url = str(page.get("url") or mobile_url)
            if (
                len(candidate) >= 20_000
                and not _amazon_blocked(candidate)
                and _same_listing_url(url, candidate_url)
            ):
                parsed = _parse_amazon_document(url, candidate, source="Amazon product page")
                if parsed.get("price"):
                    return parsed
                result_without_price = parsed
        except Exception as exc:
            errors.append(str(exc)[:160])

    attempts = 1 if option_research.network_limited() else 2
    for attempt in range(attempts):
        try:
            final_url, body, charset = _open_public_url(
                mobile_url, timeout=24, limit=2_500_000, headers=MOBILE_HEADERS
            )
            if not body or len(body) < 20_000:
                raise ValueError("Amazon returned a bot-check page instead of the product.")
            document = _decode(body, charset)
            if not _same_listing_url(url, final_url):
                raise ValueError("Amazon redirected to a different product listing.")
            parsed = _parse_amazon_document(url, document, source="Amazon product page")
            if parsed.get("price"):
                return parsed
            result_without_price = result_without_price or parsed
        except Exception as exc:
            errors.append(str(exc)[:160])
            if attempt < attempts - 1:
                option_research.bounded_sleep(1.5 + attempt * 1.5)

    if result_without_price is not None:
        return result_without_price
    detail = "; ".join(dict.fromkeys(errors))[:220]
    raise ValueError(detail or "Amazon did not return a product page.")


def _fetch_amazon_via_proxy(url: str) -> dict[str, str]:
    """Last-resort Amazon read through the Google Translate proxy."""
    _require_public_product_url(url)
    if not _host_matches(urllib.parse.urlsplit(url).hostname or "", "amazon.com"):
        raise ValueError("Not an Amazon.com product URL.")
    if not _amazon_asin(url):
        raise ValueError("Could not find an Amazon ASIN in the URL.")
    proxy_url = _translate_proxy_url(url)
    if not proxy_url:
        raise ValueError("No translation proxy URL is available for this Amazon listing.")
    _throttle("amazon-proxy", 2.0)
    _, body, charset = _open_public_url(
        proxy_url, timeout=30, limit=4_000_000, headers=BROWSER_HEADERS
    )
    document = _decode(body, charset)
    parsed = _parse_amazon_document(
        url, document, source="Amazon page via Google Translate proxy"
    )
    if not parsed.get("price"):
        raise ValueError("The Amazon proxy page did not expose a verified price.")
    return parsed


def _parse_reader_text(text: str, url: str) -> dict[str, str]:
    lowered_text = text[:4000].lower()
    if (re.search(r"warning:\s*target url returned error\s+(?:4|5)\d\d", lowered_text)
            or "please enable js and disable any ad blocker" in lowered_text
            or "robot or human" in lowered_text
            or re.search(r"^title:\s*error page \| ebay", text, re.MULTILINE | re.IGNORECASE)):
        # Jina Reader sometimes returns its own 403/error shell; never treat it
        # as product-page evidence.
        return {}
    title = ""
    match = re.search(r"^Title:\s*(.+)$", text, re.MULTILINE)
    if match:
        title = _clean_title(match.group(1))
    lines = text.splitlines()
    price_value = ""
    for pattern in (
        r"Price\s*\(\s*\$([\d,]+\.\d{2})\s*x\s*\)",
        r"\$\$([\d,]+\.\d{2})\s+\1",
        r"(?:^|\n)\s*(?:Now\s+)?Price\s*:\s*(?:USD\s*)?\$\s*([\d,]+\.\d{2})",
        r"Current\s+price\s+is\s+(?:USD\s*)?\$\s*([\d,]+\.\d{2})",
    ):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            price_value = match.group(1).replace(",", "")
            break
    if not price_value:
        anchors = [index for index, line in enumerate(lines)
                   if re.search(r"\b(?:add to cart|buy now|in stock|out of stock)\b", line, re.IGNORECASE)]
        blocked = re.compile(
            r"\b(?:free shipping|shipping|orders? over|orders? of|you save|save \$|was\b|original price|compare|"
            r"installments?|interest|total|coupon|tax|per ounce|per oz|per count|/oz|/ct|msrp|regular price|"
            r"member exclusive|discount|off\b|credit)\b", re.IGNORECASE)
        priced = re.compile(r"\$\s*([\d,]+\.\d{2})\s*\+?")
        best = None
        for index, line in enumerate(lines[:800]):
            if blocked.search(line):
                continue
            match = priced.search(line)
            if not match:
                continue
            score = 0
            stripped = line.strip(" *\t")
            if re.search(r"\b(?:now\s+)?price\s*:", line, re.IGNORECASE):
                score += 12
            if re.match(r"^(?:USD\s*)?\$\s*[\d,]+\.\d{2}\s*\+?$", stripped, re.IGNORECASE):
                score += 8
            if re.search(r"\bUSD\b", line, re.IGNORECASE):
                score += 3
            if any(abs(index - anchor) <= 18 for anchor in anchors):
                score += 5
            if index < 90:
                score += 2
            if score and (best is None or score > best[0]):
                best = (score, match.group(1).replace(",", ""))
        if best is not None:
            price_value = best[1]
    availability = ""
    if re.search(r"\bIn Stock\b", text, re.IGNORECASE):
        availability = "In stock (page data)"
    elif re.search(r"Currently unavailable|Out of [Ss]tock", text):
        availability = "Out of stock (page data)"
    elif re.search(r"\bAdd to cart\b", text, re.IGNORECASE):
        availability = "In stock (page data)"
    if not title and not price_value:
        return {}
    image_match = re.search(r'!\[[^\]]*\]\(\s*<?(https?://[^)\s>]+)', text)
    return _page_result(
        url=url,
        title=title,
        price=_format_price(price_value) or "" if price_value else "",
        price_value=price_value,
        currency="USD",
        availability=availability,
        image=image_match.group(1) if image_match else "",
        source="Jina Reader",
        verification_state="reader",
    )


def _fetch_from_search_result(url: str) -> dict[str, str]:
    """Return an exact-listing snippet as a lead, never original merchant evidence."""
    _require_public_product_url(url)
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or '').lower()
    path = urllib.parse.unquote(parsed.path)
    listing_id = ''
    for pattern in (r'/listing/(\d+)', r'/itm/(?:[^/]+/)?(\d+)'):
        match = re.search(pattern, path)
        if match:
            listing_id = match.group(1)
            break
    slug = re.sub(r'[^a-zA-Z0-9]+', ' ', path.rstrip('/').rsplit('/', 1)[-1]).strip()
    queries = [f'site:{host} {listing_id or slug}'.strip()]
    for query in queries:
        try:
            results = duckduckgo_search(query, limit=5)
        except (OSError, urllib.error.URLError, TimeoutError, ValueError):
            continue
        for result in results:
            evidence_url = result.get('url', '')
            if not _same_listing_url(url, evidence_url):
                continue
            text = f"{result.get('title', '')} {result.get('snippet', '')}"
            price_match = re.search(r'\$\s*([\d,]+(?:\.\d{2})?)', text)
            value = price_match.group(1).replace(',', '') if price_match else ''
            return _page_result(url=url, title=result.get('title', ''), price=_format_price(value) or '' if value else '',
                                price_value=value, currency='USD' if value else '',
                                source='Search result snippet (not page-verified)', verification_state='lead',
                                evidence_url=evidence_url)
    return {}


def _fetch_via_reader(url: str) -> dict[str, str]:
    _require_public_product_url(url)
    reader_url = "https://r.jina.ai/" + url
    _, body, charset = _open_public_url(
        reader_url,
        timeout=25,
        limit=2_000_000,
        headers=READER_HEADERS,
        content_types={"text/plain", "text/markdown", "text/x-markdown"},
    )
    if not body:
        raise ValueError("The reader returned no text.")
    parsed = _parse_reader_text(_decode(body, charset), url)
    if not parsed:
        raise ValueError("The reader returned a block/error page instead of product content.")
    return parsed


def _translate_proxy_url(url: str, target_lang: str = "es") -> str:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if not host or parsed.scheme not in {"http", "https"}:
        return ""
    proxy_host = host.replace(".", "-") + ".translate.goog"
    query = parsed.query
    target = (target_lang or "es").strip().lower() or "es"
    suffix = f"_x_tr_sl=auto&_x_tr_tl={target}&_x_tr_hl=en"
    return urllib.parse.urlunsplit(
        ("https", proxy_host, parsed.path or "/", f"{query}&{suffix}" if query else suffix, "")
    )


def _fetch_via_translate_proxy(url: str, target_lang: str = "es") -> dict[str, str]:
    """Last-resort public read of a merchant page through Google Translate.

    Used only after direct merchant routes fail (e.g. eBay returns its bot
    "Error Page | eBay" shell from this IP). The original merchant markup is
    parsed and attributed to the original listing URL.
    """
    _require_public_product_url(url)
    proxy_url = _translate_proxy_url(url, target_lang)
    if not proxy_url:
        raise ValueError("No translation proxy URL is available for this listing.")
    final_url, body, charset = _open_public_url(
        proxy_url, timeout=30, limit=4_000_000, headers=BROWSER_HEADERS
    )
    document = _decode(body, charset)
    if _document_challenged(document, final_url):
        raise ValueError("The proxy returned a bot challenge instead of product content.")
    parser = _ProductPageParser()
    parser.feed(document)
    parser.close()
    meta = _extract_meta(parser, url)
    raw_title = (meta.get("title") or parser.meta.get("twitter:title")
                 or " ".join(" ".join(parser.title_parts).split()))
    title = _clean_title(raw_title)
    h1 = " ".join(" ".join(parser.h1_parts).split())
    clean_h1 = _clean_title(h1)
    if clean_h1 and (not title or len(title) > 140):
        title = clean_h1
    primary = _select_primary_product(parser, title, url, requested_url=url)
    data = _extract_jsonld(parser, title, url, primary_product=primary, requested_url=url)
    if not title:
        title = _clean_title(data.get("title") or meta.get("og:title") or "")
    fallback_price: dict[str, str] = {}
    if not data.get("price") and data.get("price_status") == "unverified" and primary is None:
        fallback_price = _extract_visible_price(document) or _extract_embedded_price(document)
    value = data.get("price", "") or fallback_price.get("price", "")
    if not value:
        raise ValueError("The proxy page did not expose a verified product price.")
    return _page_result(
        url=url,
        title=title or _clean_title(data.get("title", "")),
        price=value,
        price_value=data.get("price_value", "") or fallback_price.get("price_value", ""),
        currency=data.get("currency", "") or fallback_price.get("currency", ""),
        availability=data.get("availability", "") or meta.get("availability", ""),
        condition=data.get("condition", ""),
        identifiers=_extract_identifiers("", primary),
        image=_product_image(parser, meta, primary, data, url, document),
        source="Merchant page via Google Translate proxy",
        price_status=(data.get("price_status", "unverified") if data.get("price")
                      else "verified" if fallback_price else data.get("price_status", "unverified")),
        price_reason=(data.get("price_reason", "") if data.get("price")
                      else "Matched an explicit visible price on the proxied merchant page." if fallback_price
                      else data.get("price_reason", "")),
        verification_state="merchant",
        **_primary_product_fields(primary),
    )


def _etsy_listing_id(url: str) -> str:
    match = re.search(r"/listing/(\d+)", urllib.parse.urlsplit(url).path)
    return match.group(1) if match else ""


def _etsy_money_cents(value: object) -> int:
    if isinstance(value, dict):
        try:
            amount = int(value.get("amount"))
            divisor = int(value.get("divisor") or 100) or 100
        except (TypeError, ValueError):
            return 0
        return int(round(amount * 100 / divisor))
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _etsy_variation_price_cents(payload: object, variation_id: str) -> int:
    wanted = str(variation_id or "").strip()
    if not wanted or not isinstance(payload, list):
        return 0
    for prop in payload:
        if not isinstance(prop, dict):
            continue
        for value in prop.get("values") or []:
            if not isinstance(value, dict):
                continue
            if str(value.get("listing_variation_id") or "") != wanted:
                continue
            cents = _etsy_money_cents(value.get("price"))
            if cents > 0:
                return cents
    return 0


def _etsy_api_json(url: str, referer: str, *, timeout: int = 20):
    _, body, charset = _open_public_url(
        url,
        timeout=timeout,
        limit=2_000_000,
        headers={**BROWSER_HEADERS, "Accept": "application/json, text/plain, */*", "Referer": referer},
        content_types={"application/json", "text/json", "text/plain"},
    )
    if not body:
        raise ValueError("Etsy listing API returned no data.")
    try:
        return json.loads(_decode(body, charset))
    except json.JSONDecodeError as exc:
        raise ValueError("Etsy listing API returned invalid JSON.") from exc


def _fetch_etsy_page(url: str) -> dict[str, str]:
    """Read Etsy listing title/price from Etsy's public listing JSON API.

    Etsy's HTML pages are behind DataDome bot protection, which blocks direct
    HTTP and headless browsers; the public listing API used by the listing page
    itself still serves the same merchant listing record, including the
    current promotional USD price and per-variation pricing.
    """
    _require_public_product_url(url)
    if not _host_matches(urllib.parse.urlsplit(url).hostname or "", "etsy.com"):
        raise ValueError("Not an Etsy listing URL.")
    listing_id = _etsy_listing_id(url)
    if not listing_id:
        raise ValueError("Could not find an Etsy listing ID in the URL.")
    _throttle("etsy-api", 1.0)
    payload = _etsy_api_json(
        f"https://www.etsy.com/api/v3/ajax/public/listings/{listing_id}", url
    )
    if not isinstance(payload, dict):
        raise ValueError("Etsy listing API returned an unexpected response.")
    if str(payload.get("listing_id") or "") not in {"", listing_id}:
        raise ValueError("Etsy listing API returned a different listing.")
    title = _clean_title(str(payload.get("title") or ""))
    if not title:
        raise ValueError("Etsy listing title was not available.")
    active = bool(payload.get("is_active", True)) and str(payload.get("state") or "active").lower() == "active"
    available = active and bool(payload.get("is_available", True)) and not payload.get("is_sold_out")
    currency = str(payload.get("currency_code") or "USD").upper()
    display_cents = _etsy_money_cents(payload.get("display_price_usd"))
    usd_list_cents = _etsy_money_cents(payload.get("price_usd"))
    money_cents = _etsy_money_cents(payload.get("money_price"))
    list_cents = usd_list_cents or (money_cents if currency == "USD" else 0)
    if display_cents <= 0:
        display_cents = usd_list_cents or (money_cents if currency == "USD" else 0)
    price_cents = display_cents
    requested_variation_ids = [
        value for key, value in urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query, keep_blank_values=False)
        if re.fullmatch(r"variation\d*", key.lower()) and value.strip()
    ]
    if requested_variation_ids and list_cents > 0:
        try:
            variations = _etsy_api_json(
                f"https://www.etsy.com/api/v3/ajax/public/listings/{listing_id}/variations?channel=1",
                url,
                timeout=15,
            )
        except (OSError, urllib.error.URLError, TimeoutError, ValueError):
            variations = None
        variant_cents = _etsy_variation_price_cents(variations, requested_variation_ids[0])
        if variant_cents > 0:
            if variant_cents == list_cents and display_cents > 0:
                price_cents = display_cents
            elif display_cents > 0 and display_cents < list_cents:
                price_cents = int(round(variant_cents * display_cents / list_cents))
            else:
                price_cents = variant_cents
    price_value = f"{price_cents / 100:.2f}" if price_cents > 0 else ""
    return _page_result(
        url=url,
        title=title,
        price=_format_price(price_value, "USD") or "" if price_value else "",
        price_value=price_value,
        currency="USD",
        availability="In stock (Etsy listing data)" if available else "Out of stock (Etsy listing data)",
        identifiers=f"SKU:{listing_id}",
        brand=str(payload.get("shop_name") or ""),
        image=_image_from_payload(payload),
        source="Etsy listing API",
        verification_state="merchant" if price_value else "unknown",
        price_reason="Matched Etsy's own listing record for this listing ID.",
    )


def _ebay_item_id(url: str) -> str:
    parsed = urllib.parse.urlsplit(url or "")
    host = (parsed.hostname or "").lower()
    if not _host_matches(host, "ebay.com"):
        return ""
    match = re.search(r"/itm/(?:[^/]+/)?(\d{9,})", urllib.parse.unquote(parsed.path or ""))
    return match.group(1) if match else ""


def _ebay_buybox_price(document: str) -> dict[str, str]:
    """Read eBay's buy-box price from its embedded BuyBox model or visible block.

    Only the primary listing price is used; shipping, strike-through, related
    items and recommended products are outside the buy-box region and ignored.
    """
    if not document:
        return {}

    def make(raw_value: str, currency: str = "USD") -> dict[str, str]:
        currency = (currency or "USD").strip().upper()
        formatted = _format_price(raw_value, currency)
        number = _price_number(raw_value)
        if not formatted or number is None or number <= 0:
            return {}
        return {"price": formatted, "price_value": f"{number:.2f}", "currency": currency}

    for anchor in ('"BUY_BOX"', '"binModel"'):
        index = document.find(anchor)
        if index < 0:
            continue
        region = document[index:index + 6000]
        match = re.search(
            r'"price"\s*:\s*\{.{0,1200}?"value"\s*:\s*\{\s*"value"\s*:\s*([\d,]+(?:\.\d+)?)\s*,\s*"currency"\s*:\s*"([A-Za-z]{3})"',
            region,
            re.S,
        )
        if match:
            price = make(match.group(1), match.group(2))
            if price:
                return price
    for marker in (
        r'class=["\'][^"\']*\bx-price-primary\b[^"\']*["\']',
        r'data-testid=["\']x-price-primary["\']',
    ):
        match = re.search(marker, document, re.IGNORECASE)
        if not match:
            continue
        region = document[match.start():match.start() + 1600]
        price_match = re.search(r'(?:US\s*)?\$\s*([\d,]+(?:\.\d{2})?)', _strip_tags(region))
        if not price_match:
            price_match = re.search(r'(?:US\s*)?\$\s*([\d,]+(?:\.\d{2})?)', region)
        if price_match:
            price = make(price_match.group(1), "USD")
            if price:
                return price
    return {}


def _parse_ebay_document(url: str, document: str, *, source: str) -> dict[str, str]:
    """Parse an eBay item page, using its JSON-LD Product/Offer then buy-box price."""
    if not (document or "").strip():
        raise ValueError("eBay returned no HTML content.")
    if _document_challenged(document, url):
        raise ValueError("eBay served a bot challenge instead of the product page.")
    parser = _ProductPageParser()
    parser.feed(document)
    parser.close()
    meta = _extract_meta(parser, url)
    raw_title = (meta.get("title") or parser.meta.get("twitter:title")
                 or " ".join(" ".join(parser.title_parts).split()))
    title = _clean_title(raw_title)
    clean_h1 = _clean_title(" ".join(" ".join(parser.h1_parts).split()))
    if clean_h1 and (not title or len(title) > 140):
        title = clean_h1
    if not title:
        names = []
        for root in parser.jsonld:
            for node in _walk_dicts(root):
                if "product" in _schema_types(node.get("@type")):
                    candidate = _clean_title(node.get("name") or "")
                    if candidate:
                        names.append(candidate)
        names = list(dict.fromkeys(names))
        if len(names) == 1:
            title = names[0]
    primary = _select_primary_product(parser, title, url, requested_url=url)
    data = _extract_jsonld(parser, title, url, primary_product=primary, requested_url=url)
    if not title:
        title = _clean_title(data.get("title") or meta.get("og:title") or "")
    if not title:
        raise ValueError("eBay product title was not available.")
    fallback_price: dict[str, str] = {}
    if not data.get("price") and data.get("price_status") == "unverified":
        fallback_price = _ebay_buybox_price(document)
    value = data.get("price", "") or fallback_price.get("price", "")
    availability = data.get("availability", "") or meta.get("availability", "")
    if not availability:
        # Only the buy-box region describes this listing; the rest of the page
        # can contain "out of stock" markers for recommended/related items.
        marker = re.search(
            r'class=["\'][^"\']*\bx-price-primary\b[^"\']*["\']|data-testid=["\']x-price-primary["\']',
            document, re.IGNORECASE,
        )
        region = document[marker.start():marker.start() + 2500].lower() if marker else ""
        if any(text in region for text in ("this listing sold", "listing ended", "out of stock")):
            availability = "Out of stock (page data)"
        elif any(text in region for text in ("add to cart", "buy it now", "place bid", "make offer")):
            availability = "In stock (page data)"
    return _page_result(
        url=url,
        title=title,
        price=value,
        price_value=data.get("price_value", "") or fallback_price.get("price_value", ""),
        currency=data.get("currency", "") or fallback_price.get("currency", ""),
        availability=availability,
        condition=data.get("condition", ""),
        identifiers=_extract_identifiers("", primary),
        image=_product_image(parser, meta, primary, data, url, document),
        source=source,
        price_status=(data.get("price_status", "unverified") if data.get("price")
                      else "verified" if fallback_price else data.get("price_status", "unverified")),
        price_reason=(data.get("price_reason", "") if data.get("price")
                      else "Matched eBay's buy-box price for the requested listing." if fallback_price
                      else data.get("price_reason", "")),
        verification_state="merchant" if value else "unknown",
        **_primary_product_fields(primary),
    )


def _ebay_item_matches_document(item_id: str, final_url: str, document: str) -> bool:
    if item_id in (final_url or ""):
        return True
    for pattern in (
        r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']',
        r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\']([^"\']+)["\']',
    ):
        match = re.search(pattern, document or "", re.IGNORECASE)
        if match and "/itm/" in match.group(1):
            return item_id in match.group(1)
    return f"/itm/{item_id}" in (document or "") or f"%2Fitm%2F{item_id}" in (document or "")


def _parse_ebay_search_document(url: str, document: str, item_id: str) -> dict[str, str]:
    """Fallback: read the exact item card from eBay's own search results page."""
    if not (document or "").strip():
        raise ValueError("eBay search returned no HTML content.")
    if _document_challenged(document, url):
        raise ValueError("eBay search served a bot challenge.")
    for link in re.finditer(r'/itm/(?:[^/"\'?]+/)?' + re.escape(item_id) + r'(?!\d)', document):
        window = document[link.start():link.start() + 14000]
        next_other = re.search(r'/itm/(?:[^/"\'?]+/)?(?!' + re.escape(item_id) + r')\d{9,}', window[12:])
        if next_other:
            window = window[:next_other.start() + 12]
        price_block = re.search(
            r'class=["\'][^"\']*\b(?:s-card__price|s-item__price)\b[^"\']*["\'][^>]*>',
            window, re.IGNORECASE,
        )
        if not price_block:
            continue
        price_text = _strip_tags(window[price_block.end():price_block.end() + 400])
        price_match = re.search(r'(?:US\s*)?\$\s*([\d,]+\.\d{2})', price_text)
        if not price_match:
            continue
        value = price_match.group(1).replace(",", "")
        formatted = _format_price(value, "USD")
        if not formatted:
            continue
        title_match = re.search(
            r'class=["\'][^"\']*\b(?:s-card__title|s-item__title)\b[^"\']*["\'][^>]*>(.{0,500}?)</(?:span|div|h\d)>',
            window, re.S | re.IGNORECASE,
        )
        title = _clean_title(_strip_tags(title_match.group(1))) if title_match else ""
        if not title:
            continue
        condition = ""
        lowered = _strip_tags(window).lower()
        if "pre-owned" in lowered or "preowned" in lowered:
            condition = "Used"
        elif "refurbished" in lowered:
            condition = "Refurbished"
        elif "brand new" in lowered or "new (other)" in lowered:
            condition = "New"
        image_match = re.search(
            r'<img[^>]+(?:src|data-src)=["\']([^"\']+)["\'][^>]*>', window, re.IGNORECASE
        )
        return _page_result(
            url=url,
            title=title,
            price=formatted,
            price_value=f"{_price_number(value):.2f}",
            currency="USD",
            condition=condition,
            image=image_match.group(1) if image_match else "",
            source="eBay search results page via Google Translate proxy",
            price_status="verified",
            price_reason="Matched the exact eBay item ID and its price on eBay's search results page.",
            verification_state="merchant",
        )
    raise ValueError("eBay search results did not show the requested item ID with a price.")


def _fetch_ebay_page(url: str) -> dict[str, str]:
    """eBay adapter: direct page, rotating-language proxy, then exact-ID search.

    eBay blocks ordinary direct and headless-browser requests from many IPs.
    Its item page usually remains readable through Google Translate, and the
    same listing's price is also visible on eBay's own search results page.
    """
    _require_public_product_url(url)
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not _host_matches(host, "ebay.com"):
        raise ValueError("Not an eBay.com product URL.")
    item_id = _ebay_item_id(url)
    if not item_id:
        raise ValueError("Could not find an eBay item ID in the URL.")
    _throttle("ebay-page", 1.0)
    errors: list[str] = []
    best: dict[str, str] | None = None
    started = time.monotonic()
    route_budget = 30.0

    def time_left(default: float) -> float:
        return max(1.0, min(default, route_budget - (time.monotonic() - started)))

    def has_budget() -> bool:
        return time.monotonic() - started < route_budget

    try:
        final_url, body, charset = _open_public_url(
            url, timeout=time_left(15.0), limit=4_000_000, headers=BROWSER_HEADERS, use_session=False
        )
        document = _decode(body, charset)
        if not body or len(body) < 20_000:
            raise ValueError("eBay returned an empty or bot-check page.")
        if _document_challenged(document, final_url):
            raise ValueError("eBay served a bot challenge instead of the product page.")
        if not _ebay_item_matches_document(item_id, final_url, document):
            raise ValueError("eBay redirected to a different listing.")
        parsed = _parse_ebay_document(url, document, source="eBay product page")
        if parsed.get("price"):
            return parsed
        best = parsed
    except Exception as exc:
        errors.append(f"direct: {exc}"[:180])

    langs = EBAY_TRANSLATE_LANGS if not option_research.network_limited() else EBAY_TRANSLATE_LANGS[:1]
    for lang in langs:
        if not has_budget():
            errors.append("proxy: time budget reached")
            break
        try:
            proxy_url = _translate_proxy_url(url, lang)
            if not proxy_url:
                raise ValueError("No translation proxy URL is available for this eBay listing.")
            _, body, charset = _open_public_url(
                proxy_url, timeout=time_left(18.0), limit=4_000_000, headers=BROWSER_HEADERS
            )
            document = _decode(body, charset)
            if not body or len(body) < 20_000:
                raise ValueError("The proxy returned an empty page.")
            if _document_challenged(document, proxy_url):
                raise ValueError("The proxy returned a bot challenge instead of product content.")
            if not _ebay_item_matches_document(item_id, proxy_url, document):
                raise ValueError("The proxy page did not identify the requested listing.")
            parsed = _parse_ebay_document(
                url, document, source="eBay product page via Google Translate proxy"
            )
            if parsed.get("price"):
                return parsed
            best = best or parsed
        except Exception as exc:
            errors.append(f"proxy {lang}: {exc}"[:160])

    for lang in langs[:2]:
        if not has_budget():
            break
        try:
            search_url = _translate_proxy_url(
                f"https://www.ebay.com/sch/i.html?_nkw={urllib.parse.quote(item_id)}", lang
            )
            if not search_url:
                raise ValueError("No translation proxy URL is available for the eBay search.")
            _, body, charset = _open_public_url(
                search_url, timeout=time_left(18.0), limit=3_500_000, headers=BROWSER_HEADERS
            )
            document = _decode(body, charset)
            if not body or len(body) < 20_000:
                raise ValueError("The search page returned an empty page.")
            if _document_challenged(document, search_url):
                raise ValueError("The search page served a bot challenge.")
            parsed = _parse_ebay_search_document(url, document, item_id)
            if parsed.get("price"):
                return parsed
        except Exception as exc:
            errors.append(f"search {lang}: {exc}"[:160])

    if _browser_enabled() and has_budget():
        try:
            page = _browser.fetch_html(url, timeout=option_research.remaining_timeout(time_left(18.0)))
            document = str(page.get("html") or "")
            candidate_url = str(page.get("url") or url)
            if (len(document) >= 20_000 and not _document_challenged(document, candidate_url)
                    and _ebay_item_matches_document(item_id, candidate_url, document)):
                parsed = _parse_ebay_document(url, document, source="eBay product page")
                if parsed.get("price"):
                    return parsed
                best = best or parsed
        except Exception as exc:
            errors.append(f"browser: {exc}"[:160])

    if best is not None:
        return best
    detail = "; ".join(dict.fromkeys(errors))[:220]
    raise ValueError(detail or "eBay did not return a product page.")


def _page_cache_seconds(result: dict) -> int:
    """Cache verified prices longer than failed/unpriced lookups."""
    if result.get("price") and result.get("price_status") == "verified":
        return PAGE_CACHE_SECONDS
    return FAILED_PAGE_CACHE_SECONDS


def _fetch_product_page_uncached(url: str, host: str, zipcode: str) -> dict[str, str]:
    """Try each adapter for this retailer and keep the richest answer."""

    def generic() -> dict[str, str]:
        return _fetch_generic_page(url)

    def reader() -> dict[str, str]:
        return _fetch_via_reader(url)

    def proxy() -> dict[str, str]:
        return _fetch_via_translate_proxy(url)

    if _host_matches(host, "target.com"):
        attempts = [
            lambda: _fetch_target_page(url, zipcode),
            lambda: _fetch_target_seo_page(url),
            generic,
            reader,
            proxy,
        ]
    elif _host_matches(host, "walmart.com"):
        attempts = [lambda: _fetch_walmart_page(url), generic, reader, proxy]
    elif _host_matches(host, "amazon.com"):
        attempts = [lambda: _fetch_amazon_page(url), reader, lambda: _fetch_amazon_via_proxy(url)]
    elif _host_matches(host, "etsy.com"):
        attempts = [lambda: _fetch_etsy_page(url), generic, reader, proxy]
    elif _host_matches(host, "ebay.com"):
        attempts = [lambda: _fetch_ebay_page(url), generic, reader, proxy]
    else:
        attempts = [generic, reader, proxy]

    errors: list[str] = []
    result: dict[str, str] | None = None
    for attempt in attempts:
        try:
            candidate = attempt()
        except (
            OSError,
            urllib.error.URLError,
            TimeoutError,
            ValueError,
            KeyError,
            json.JSONDecodeError,
        ) as exc:
            errors.append(str(exc)[:160])
            continue
        except Exception as exc:  # pragma: no cover - browser/driver surprises
            errors.append(str(exc)[:160])
            continue
        if not candidate:
            continue
        if candidate.get('price_status') in {'rejected', 'ambiguous'}:
            result = candidate
            break
        if candidate.get("price"):
            result = candidate
            break
        if result is None and (candidate.get("title") or candidate.get("availability")):
            result = candidate

    if (result is None or not result.get("price")) and (result or {}).get('price_status') not in {'rejected', 'ambiguous'}:
        fallback = _fetch_from_search_result(url)
        if fallback.get("price") or (result is None and fallback.get("title")):
            result = fallback
    if result is None:
        detail = "; ".join(dict.fromkeys(errors))[:220]
        result = _page_result(url=url, error=detail or "No page data was returned.")
    if not result.get("title"):
        result["title"] = ""
    return result


def fetch_product_page(url: str, zipcode: str = "") -> dict[str, str]:
    """Return title, price, availability, and source for a product page.

    ``zipcode`` is used by retailer adapters that price against a local store
    (currently Target).  Results are cached briefly so a research run does not
    request the same page repeatedly.  Requests to one retailer are serialized
    to avoid tripping per-site rate limits during a parallel preflight.
    """
    option_research.check_deadline()
    _require_public_product_url(url)
    key = (url, zipcode or "")
    with _PAGE_LOCK:
        cached = _PAGE_CACHE.get(key)
        if cached and time.monotonic() - cached[0] < _page_cache_seconds(cached[1]):
            return dict(cached[1])

    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    lock = _host_lock(host)
    if option_research.network_limited():
        if not lock.acquire(timeout=option_research.remaining_timeout(30)):
            raise TimeoutError("Option research timed out waiting for the retailer")
    else:
        lock.acquire()
    try:
        option_research.check_deadline()
        with _PAGE_LOCK:
            cached = _PAGE_CACHE.get(key)
            if cached and time.monotonic() - cached[0] < _page_cache_seconds(cached[1]):
                return dict(cached[1])
        result = _fetch_product_page_uncached(url, host, zipcode)
        retryable_host = any(_host_matches(host, domain) for domain in (
            "target.com", "walmart.com", "amazon.com", "ebay.com", "etsy.com"
        ))
        rejected = result.get("price_status") in {"rejected", "ambiguous"}
        needs_retry = bool(result.get("error")) or (not result.get("price") and not rejected)
        if not option_research.network_limited() and retryable_host and needs_retry:
            # Retailers occasionally serve a bot/empty variant or rate-limit a
            # burst; retry after a short backoff with a fresh session.
            for attempt in range(2):
                time.sleep(1.5 + attempt * 2.0)
                with _HOST_SESSIONS_GUARD:
                    _HOST_SESSIONS.pop(host.removeprefix("www."), None)
                if _browser is not None:
                    try:
                        _browser.clear_cache()
                    except Exception:
                        pass
                retry = _fetch_product_page_uncached(url, host, zipcode)
                result = retry
                if retry.get("price") or retry.get("price_status") in {"rejected", "ambiguous"}:
                    break
        with _PAGE_LOCK:
            _PAGE_CACHE[key] = (time.monotonic(), dict(result))
    finally:
        lock.release()
    return result


# ---------------------------------------------------------------------------
# No-key research report
# ---------------------------------------------------------------------------


def marketplace_queries(
    name: str, *, condition: str = "any", limit: int = 3, identifiers: str = ""
) -> list[tuple[str, str]]:
    """``site:`` searches against the best-matching library sources."""
    if _marketplace_library is None or not name.strip():
        return []
    try:
        return _marketplace_library.site_search_queries(
            name, condition=condition, limit=limit, identifiers=identifiers
        )
    except Exception:  # pragma: no cover - library parsing is defensive already
        return []


def _query_results(
    name: str, zipcode: str, personal_care: bool
) -> list[tuple[str, str, list[dict[str, str]], str]]:
    place = zipcode if zipcode else "United States"
    groups = [
        ("Same product from another source — search leads", f'"{name}" price {place}'),
    ]
    if personal_care:
        groups.extend(
            [
                ("Potential personal-care alternatives (confirm EWG Verified)", f'cheaper alternative to "{name}" EWG Verified {place}'),
                ("EWG Verified record search leads", f'"{name}" EWG Verified site:ewg.org/ewgverified'),
            ]
        )
    else:
        groups.append(("Potential cheaper alternative search leads", f'cheaper alternative to "{name}" product price {place}'))

    for host, query in marketplace_queries(name, condition="any", limit=3):
        groups.append((f"Marketplace search \u00b7 {host}", query))

    output = []
    for label, query in groups:
        try:
            results = duckduckgo_search(query)
            if results:
                try:
                    page = fetch_product_page(results[0]["url"], zipcode)
                    results[0]["page_price"] = page.get("price", "")
                    results[0]["page_availability"] = page.get("availability", "")
                except (OSError, urllib.error.URLError, TimeoutError, ValueError):
                    pass
            output.append((label, query, results, ""))
        except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
            output.append((label, query, [], f"Search request failed: {str(exc)[:180]}"))
    return output


def run_public_web_research(
    markdown: str,
    zipcode: str,
    tax_rate: str,
    location: str,
    progress: Callable[[int, int, str], None] | None = None,
) -> tuple[str, list[str]]:
    """Gather public search leads and structured page data without a model key."""
    products = extract_product_links(markdown)
    if not products:
        raise ValueError("No in-scope product links were found.")

    def research_one(item: dict[str, str]) -> dict[str, object]:
        try:
            page = fetch_product_page(item["url"], zipcode)
        except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
            page = {"url": item["url"], "error": str(exc)[:180]}
        name = item["name"]
        if not name or name.lower().startswith(("http://", "https://")):
            name = str(page.get("title") or "").strip() or name
        if not name:
            name = urllib.parse.urlsplit(item["url"]).hostname or "Product link"
        # Short input labels such as "floss" produce generic search results;
        # prefer the verified page title for the actual search queries.
        search_name = str(page.get("title") or name).strip() or name
        personal_care = bool(PERSONAL_CARE_RE.search(name) or PERSONAL_CARE_RE.search(search_name))
        groups = _query_results(search_name, zipcode, personal_care)
        return {"input": item, "name": name, "page": page, "groups": groups}

    completed: list[dict[str, object] | None] = [None] * len(products)
    with ThreadPoolExecutor(max_workers=min(4, len(products))) as executor:
        futures = {executor.submit(research_one, item): index for index, item in enumerate(products)}
        finished = 0
        for future in as_completed(futures):
            index = futures[future]
            try:
                completed[index] = future.result()
            except Exception as exc:
                item = products[index]
                completed[index] = {
                    "input": item,
                    "name": item["name"] or "Product link",
                    "page": {},
                    "groups": [],
                    "error": str(exc)[:180],
                }
            finished += 1
            if progress:
                progress(finished, len(products), str(completed[index].get("name", "Product")))

    lines = [
        "# Web research leads (no API key)",
        "",
        f"Search area: {location or 'United States'} · ZIP {zipcode or 'not set'} · tax rate entered: {tax_rate}% · gathered using public web search.",
        "",
        "These are research leads, not a verified final wishlist. Confirm that each page is the exact product, check live price and stock at the retailer, and confirm shipping, tax, and any EWG Verified record before using an offer. Search snippets may be stale. The app does not infer delivered totals in this mode.",
        "",
    ]
    current_section: str | None = None
    for result in completed:
        if result is None:
            continue
        item = result["input"]
        page = result["page"]
        section = item.get("section", "")
        if section and section != current_section:
            lines.extend([f"## {section}", ""])
            current_section = section
        name = str(result.get("name") or "Product link").replace("[", "\\[").replace("]", "\\]")
        url = item["url"]
        lines.append(f"- [{name}](<{url}>)")
        if page.get("price") or page.get("availability"):
            details = "; ".join(
                value
                for value in (page.get("price"), page.get("availability"))
                if value
            )
            source = f" ({page['source']})" if page.get("source") else ""
            lines.append(f"  - Original page structured data: {details}{source}. Verify it on the page.")
        elif page.get("error"):
            lines.append(f"  - Original page details could not be read: {page['error']}")
        else:
            lines.append("  - Original page did not expose a structured current price or availability.")
        for label, query, found, error in result.get("groups", []):
            if error or not found:
                continue
            lines.append(f"  - **{label}**")
            for candidate in found:
                title = str(candidate.get("title") or candidate["url"]).replace("[", "\\[").replace("]", "\\]")
                snippet = " ".join(str(candidate.get("snippet", "")).split())
                details = "; ".join(
                    value
                    for value in (candidate.get("page_price"), candidate.get("page_availability"))
                    if value
                )
                entry = f"    - [{title}](<{candidate['url']}>)"
                if details:
                    entry += f" — Page data: {details}. Verify it on the page."
                if snippet:
                    entry += f" — Search snippet: {snippet}"
                lines.append(entry)
        lines.append("")

    warnings = [
        "Web results are leads. Review product pages and verify price, stock, shipping, tax, and required EWG records before treating any result as an alternative."
    ]
    return "\n".join(lines).rstrip() + "\n", warnings
