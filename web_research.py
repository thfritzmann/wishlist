"""API-key-free web search and product-page metadata for research leads."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Callable


APP_NAME = "Wishlist Researcher"
SEARCH_URL_RE = re.compile(r"(?:/search(?:/|\?|$)|/s\?|[?&](?:q|_nkw)=|/shop/[^\s?]*\?_nkw=)", re.IGNORECASE)
PERSONAL_CARE_RE = re.compile(
    r"\b(?:toothpaste|toothbrush|floss|mouthwash|shampoo|conditioner|face wash|face cleanser|body wash|beard oil|deodorant|lotion|moisturizer|lip balm|styling gel)\b",
    re.IGNORECASE,
)
LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)", re.IGNORECASE)
RAW_URL_RE = re.compile(r"(?<!\()https?://[^\s)>]+", re.IGNORECASE)
LIST_ITEM_RE = re.compile(r"^( *)(?:[-*+]|\d+[.)])\s+(.+)$")
HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
NEED_RESEARCH_RE = re.compile(r"\bneed\s+research\b", re.IGNORECASE)


def _is_public_http_url(url: str, *, resolve_host: bool = False) -> bool:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.rstrip(".").lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        address = ipaddress.ip_address(host)
        return address.is_global
    except ValueError:
        if not resolve_host:
            return True
        try:
            addresses = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        except OSError:
            return False
        return bool(addresses) and all(ipaddress.ip_address(item[4][0].split("%", 1)[0]).is_global for item in addresses)


class _PublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_public_http_url(newurl, resolve_host=True):
            raise ValueError("The page redirected to a non-public address; the request was stopped.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_public_url(url: str, *, timeout: int, limit: int = 2_000_000):
    if not _is_public_http_url(url, resolve_host=True):
        raise ValueError("Only public HTTP and HTTPS product pages can be fetched.")
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "WishlistResearcher/0.2 (product research; https://github.com/thfritzmann/wishlist)",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
        },
    )
    opener = urllib.request.build_opener(_PublicRedirectHandler())
    with opener.open(request, timeout=timeout) as response:
        content_type = response.headers.get_content_type()
        if content_type not in {"text/html", "application/xhtml+xml"}:
            return response.geturl(), "", response.headers.get_content_charset() or "utf-8"
        return response.geturl(), response.read(limit), response.headers.get_content_charset() or "utf-8"


def extract_product_links(markdown: str) -> list[dict[str, str]]:
    """Extract top-level product links while leaving need-research sections out."""
    lines: list[str] = []
    skipped_heading_depth: int | None = None
    for line in markdown.splitlines():
        heading = HEADING_RE.match(line)
        if heading:
            depth = len(heading.group(1))
            if skipped_heading_depth is None or depth <= skipped_heading_depth:
                skipped_heading_depth = depth if NEED_RESEARCH_RE.search(heading.group(2)) else None
        if skipped_heading_depth is None:
            lines.append(line)

    rows = [LIST_ITEM_RE.match(line) for line in lines]
    indents = [len(match.group(1)) for match in rows if match]
    top_indent = min(indents) if indents else None
    entries: list[dict[str, str]] = []
    section = ""

    for line, row in zip(lines, rows):
        heading = HEADING_RE.match(line)
        if heading:
            section = heading.group(2).strip()
            continue
        if top_indent is not None:
            if not row or len(row.group(1)) != top_indent:
                continue
            body = row.group(2)
        else:
            body = line

        markdown_links = [(label.strip(), url.rstrip(".,;:)]}\"'")) for label, url in LINK_RE.findall(body)]
        urls = [url for _, url in markdown_links]
        for url in RAW_URL_RE.findall(body):
            cleaned = url.rstrip(".,;:)]}\"'")
            if cleaned not in urls:
                urls.append(cleaned)
        for url in urls:
            label = next((text for text, linked_url in markdown_links if linked_url == url and text), "")
            fallback = re.sub(r"\[([^\]]*)\]\(https?://[^)\s]+\)", r"\1", body)
            fallback = RAW_URL_RE.sub("", fallback)
            fallback = LIST_ITEM_RE.sub("", fallback).strip(" -*+,:;()\t")
            name = label or fallback
            entries.append({"name": name, "url": url, "section": section})
    return entries


class _SearchResultParser(HTMLParser):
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
            url = self.current["url"]
            parsed = urllib.parse.urlsplit(url)
            if parsed.hostname and parsed.hostname.lower().endswith("duckduckgo.com"):
                target = urllib.parse.parse_qs(parsed.query).get("uddg", [""])[0]
                if target:
                    url = urllib.parse.unquote(target)
            self.current["url"] = url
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


def duckduckgo_search(query: str, limit: int = 4) -> list[dict[str, str]]:
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query, "kl": "us-en"})
    final_url, body, charset = _open_public_url(url, timeout=18, limit=3_000_000)
    if not body:
        return []
    parser = _SearchResultParser()
    try:
        document = body.decode(charset, errors="replace")
    except LookupError:
        document = body.decode("utf-8", errors="replace")
    parser.feed(document)
    parser.close()
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for result in parser.results:
        target = result["url"]
        if not _is_public_http_url(target) or SEARCH_URL_RE.search(urllib.parse.urlsplit(target).path + "?" + urllib.parse.urlsplit(target).query):
            continue
        if target in seen:
            continue
        seen.add(target)
        result["snippet"] = result.get("snippet", "")[:280]
        results.append(result)
        if len(results) >= limit:
            break
    return results


class _ProductPageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title_parts: list[str] = []
        self.in_title = False
        self.script_type = ""
        self.script_parts: list[str] = []
        self.jsonld: list[object] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key.lower(): value or "" for key, value in attrs}
        if tag == "meta":
            key = (values.get("property") or values.get("name") or values.get("itemprop") or "").lower()
            if key and values.get("content"):
                self.meta[key] = values["content"].strip()
        elif tag == "title":
            self.in_title = True
        elif tag == "script" and "ld+json" in values.get("type", "").lower():
            self.script_type = "ld+json"
            self.script_parts = []

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        if self.script_type:
            self.script_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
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
        number = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number <= 0:
        return None
    if currency.upper() == "USD":
        return f"${number:,.2f} USD"
    return f"{currency.upper()} {number:,.2f}"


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


def fetch_product_page(url: str) -> dict[str, str]:
    final_url, body, charset = _open_public_url(url, timeout=16)
    if not body:
        return {"url": final_url}
    parser = _ProductPageParser()
    try:
        document = body.decode(charset, errors="replace")
    except LookupError:
        document = body.decode("utf-8", errors="replace")
    parser.feed(document)
    parser.close()

    title = parser.meta.get("og:title") or parser.meta.get("twitter:title") or " ".join(" ".join(parser.title_parts).split())
    price = None
    currency = "USD"
    availability = None
    for root in parser.jsonld:
        for item in _walk_dicts(root):
            item_type = item.get("@type", "")
            type_names = item_type if isinstance(item_type, list) else [item_type]
            if not any(str(name).lower().rsplit("/", 1)[-1] in {"product", "offer", "aggregateoffer"} for name in type_names):
                continue
            currency = str(item.get("priceCurrency") or currency)
            raw_price = item.get("price") or item.get("lowPrice")
            if raw_price is None:
                spec = item.get("priceSpecification")
                if isinstance(spec, dict):
                    raw_price = spec.get("price") or spec.get("minPrice")
                    currency = str(spec.get("priceCurrency") or currency)
            price = _format_price(raw_price, currency)
            availability = _availability(item.get("availability"))
            if price or availability:
                break
        if price or availability:
            break

    if not price:
        raw_price = parser.meta.get("product:price:amount") or parser.meta.get("og:price:amount") or parser.meta.get("product:price")
        currency = parser.meta.get("product:price:currency") or parser.meta.get("og:price:currency") or "USD"
        price = _format_price(raw_price, currency)
    if not availability:
        availability = _availability(parser.meta.get("product:availability") or parser.meta.get("og:availability"))
    return {"url": final_url, "title": title, "price": price or "", "availability": availability or ""}


def _query_results(name: str, zipcode: str, personal_care: bool) -> list[tuple[str, str, list[dict[str, str]], str]]:
    place = zipcode if zipcode else "United States"
    groups = [
        ("Same product from another source — search leads", f'"{name}" product buy price {place}'),
    ]
    if personal_care:
        groups.extend([
            ("Potential personal-care alternatives (confirm EWG Verified)", f'cheaper alternative to "{name}" EWG Verified buy {place}'),
            ("EWG Verified record search leads", f'"{name}" EWG Verified site:ewg.org/ewgverified'),
        ])
    else:
        groups.append(("Potential cheaper alternative search leads", f'cheaper alternative to "{name}" product price {place}'))

    output = []
    for label, query in groups:
        try:
            results = duckduckgo_search(query)
            if results:
                try:
                    page = fetch_product_page(results[0]["url"])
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
            page = fetch_product_page(item["url"])
        except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
            page = {"url": item["url"], "error": str(exc)[:180]}
        name = item["name"]
        if not name or name.lower().startswith(("http://", "https://")):
            name = str(page.get("title") or "").strip() or name
        if not name:
            name = urllib.parse.urlsplit(item["url"]).hostname or "Product link"
        groups = _query_results(name, zipcode, bool(PERSONAL_CARE_RE.search(name)))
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
                completed[index] = {"input": item, "name": item["name"] or "Product link", "page": {}, "groups": [], "error": str(exc)[:180]}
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
            details = "; ".join(value for value in (page.get("price"), page.get("availability")) if value)
            lines.append(f"  - Original page structured data: {details}. Verify it on the page.")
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
                details = "; ".join(value for value in (candidate.get("page_price"), candidate.get("page_availability")) if value)
                entry = f"    - [{title}](<{candidate['url']}>)"
                if details:
                    entry += f" — Page data: {details}. Verify it on the page."
                if snippet:
                    entry += f" — Search snippet: {snippet}"
                lines.append(entry)
        lines.append("")

    warnings = ["Web results are leads. Review product pages and verify price, stock, shipping, tax, and required EWG records before treating any result as an alternative."]
    return "\n".join(lines).rstrip() + "\n", warnings
