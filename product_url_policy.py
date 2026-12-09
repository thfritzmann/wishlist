"""Initial product-request validation shared by HTTP and browser adapters.

This guards the initial URL and DNS lookup. It does not pin DNS to a transport
connection or intercept Chromium redirects/subresources. Callers must not claim
that these checks provide a complete browser network-isolation boundary.
"""
from __future__ import annotations

import ipaddress
import socket
import urllib.parse


def host_matches(host: str, domain: str) -> bool:
    host = (host or '').lower().rstrip('.')
    domain = (domain or '').lower().strip('.')
    return bool(domain) and (host == domain or host.endswith('.' + domain))


def _public_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.split('%', 1)[0])
    except ValueError:
        return False
    return address.is_global and not (
        address.is_loopback or address.is_link_local or address.is_multicast
        or address.is_unspecified or address.is_reserved
    )


def is_public_http_url(url: str, *, resolve_host: bool = False) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme.lower() not in {'http', 'https'} or not parsed.hostname:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            return False
        host = parsed.hostname.rstrip('.').lower()
        if host in {'localhost', 'localhost.localdomain'} or host.endswith(('.localhost', '.local', '.internal')):
            return False
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if not resolve_host:
                return True
            addresses = socket.getaddrinfo(host, port or (443 if parsed.scheme.lower() == 'https' else 80), type=socket.SOCK_STREAM)
            return bool(addresses) and all(_public_address(item[4][0]) for item in addresses)
        return _public_address(host)
    except (ValueError, TypeError, OSError, UnicodeError):
        return False


def require_public_http_url(url: str) -> None:
    if not is_public_http_url(url, resolve_host=True):
        raise ValueError('Only public HTTP and HTTPS product URLs without embedded credentials can be fetched.')
