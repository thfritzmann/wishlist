"""Conservative identity checks for excluding originals from similar offers."""
from __future__ import annotations
import re
import urllib.parse
from web_research import product_identity

_GTIN = {'gtin', 'gtin8', 'gtin12', 'gtin13', 'gtin14', 'upc', 'ean'}
_SELECTORS = {'variant', 'variantid', 'variation', 'variationid', 'skuid', 'sku'}


def _normal(value):
    return re.sub(r'[^a-z0-9]', '', str(value or '').casefold())


def _identifiers(row):
    fields = row.get('identifiers')
    return {_normal(key): value for key, value in fields.items()} if isinstance(fields, dict) else {}


def _gtins(row):
    values = set()
    for key, raw in _identifiers(row).items():
        text = str(raw or '').strip()
        if key not in _GTIN or not re.fullmatch(r'[0-9]{8}|[0-9]{12,14}', text):
            continue
        # Weight from the rightmost data digit; never accept a bad check digit.
        checksum = sum(int(digit) * (3 if index % 2 == 0 else 1)
                       for index, digit in enumerate(reversed(text[:-1])))
        if (checksum + int(text[-1])) % 10 == 0:
            values.add(text.zfill(14))
    return values


def _variants(row):
    raw = row.get('variants')
    values = {_normal(k): _normal(v) for k, v in raw.items() if v is not None and str(v).strip()} if isinstance(raw, dict) else {}
    result = {}
    aliases = {'packsize': 'pack', 'packcount': 'pack', 'count': 'pack', 'flavour': 'flavor', 'colour': 'color'}
    for key, value in values.items():
        result[aliases.get(key, key)] = value
    title = str(row.get('title') or row.get('page_title') or row.get('name') or '')
    match = re.search(r'\b(?:pack\s+of\s*(\d+)|(\d+)\s*[- ]?\s*(?:packs?|pk|count|ct))\b', title, re.I)
    if match:
        result.setdefault('pack', next(value for value in match.groups() if value))
    return result


def _selectors(url):
    return {_normal(k): v.casefold() for k, v in urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)
            if _normal(k) in _SELECTORS and v}


def _url_key(url):
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or '').casefold().removeprefix('www.')
    if parsed.scheme not in {'http', 'https'} or not host:
        return None
    # Keep every unknown query selector; remove only recognized tracking fields.
    query = sorted((k, v) for k, v in urllib.parse.parse_qsl(parsed.query)
                   if not k.casefold().startswith('utm_') and k.casefold() not in {'tag', 'ref', 'ref_', 'fbclid', 'gclid'})
    return host, parsed.path.rstrip('/'), tuple(query)


def _brand(row):
    brand = row.get('brand')
    return _normal(brand.get('name')) if isinstance(brand, dict) else _normal(brand)


def is_original_product(candidate: dict, originals: list[dict]) -> bool:
    if not isinstance(candidate, dict):
        return False
    url = str(candidate.get('url') or candidate.get('final_url') or '')
    candidate_variants = _variants(candidate)
    for original in originals:
        if not isinstance(original, dict):
            continue
        source = str(original.get('url') or original.get('final_url') or '')
        try:
            selectors, source_selectors = _selectors(url), _selectors(source)
            left_url, right_url = _url_key(url), _url_key(source)
            identity = product_identity(url) if left_url else ''
            source_identity = product_identity(source) if right_url else ''
            same_family = bool((left_url and right_url and left_url[:2] == right_url[:2])
                               or (identity and identity == source_identity))
            # A retailer's variant IDs are local; compare them only within its
            # own listing family, never between two different merchants.
            if same_family and selectors and source_selectors and selectors != source_selectors:
                continue
            variants = _variants(original)
            if any(candidate_variants[k] != variants[k] for k in candidate_variants.keys() & variants.keys()):
                continue
            if url and source:
                if left_url is not None and left_url == right_url:
                    return True
                if identity and identity == source_identity and selectors == source_selectors:
                    return True
            # Missing one side of an explicit pack/variant is ambiguous.
            if candidate_variants != variants:
                continue
            if selectors != source_selectors and not candidate_variants:
                continue
            if _gtins(candidate) & _gtins(original):
                return True
            brand = _brand(candidate)
            candidate_models = {_normal(v) for k, v in _identifiers(candidate).items() if k in {'mpn', 'model', 'modelnumber'} and _normal(v)}
            original_models = {_normal(v) for k, v in _identifiers(original).items() if k in {'mpn', 'model', 'modelnumber'} and _normal(v)}
            if brand and brand == _brand(original) and candidate_models & original_models:
                return True
        except (ValueError, TypeError):
            continue
    return False
