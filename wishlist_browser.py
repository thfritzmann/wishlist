"""Headless Chromium page access for wishlist research.

The research pipeline needs to read real product pages.  Plain HTTP requests are
blocked or served a stripped-down page by most large retailers, so this module
drives a headless Chromium (Chrome, or Edge as a Chromium fallback) through
Selenium and returns the rendered DOM.

Everything here is best-effort and failure tolerant: if Selenium or a browser is
missing, :class:`BrowserUnavailable` is raised and the caller falls back to the
plain HTTP path in :mod:`web_research`.

Configuration (environment variables, all optional):

``WISHLIST_BROWSER``
    ``selenium`` (default) or ``off`` to disable the browser entirely.
``WISHLIST_BROWSER_HEADLESS``
    ``1`` (default) for headless, ``0`` to watch the browser work.
``WISHLIST_BROWSER_WORKERS``
    Number of browser instances kept in the pool (default ``3``).
``WISHLIST_CHROME_BINARY``
    Explicit path to a Chrome/Chromium executable.
``WISHLIST_CHROMEDRIVER``
    Explicit path to a chromedriver executable.  When unset, Selenium Manager
    resolves or downloads a matching driver.
``WISHLIST_BROWSER_TIMEOUT``
    Per-page load timeout in seconds (default ``30``).
"""

from __future__ import annotations

import atexit
import os

import option_research

import queue
import re
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CACHE_SECONDS = 8 * 60
MAX_CACHE_ENTRIES = 300

# Pages that mean "you were blocked", not "this is the product".
_CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "access denied",
    "are you a robot",
    "robot check",
    "pardon our interruption",
    "security measure",
    "verify you are a human",
    "unusual traffic",
    "enable javascript and cookies to continue",
    "request unsuccessful",
    "robot or human",
    "access to this page has been denied",
    "quick verification",
    "press & hold to confirm",
    "error page | ebay",
    "something went wrong on our end",
    "please enable js",
)

_CACHE: dict[str, tuple[float, dict[str, str]]] = {}
_CACHE_LOCK = threading.Lock()

_STATE_LOCK = threading.Lock()
_STATE: dict[str, object] = {"enabled": None, "reason": "", "error": ""}



import product_url_policy as _url_policy

class BrowserUnavailable(RuntimeError):
    """Raised when no usable browser can be started."""


class BrowserBlocked(RuntimeError):
    """Raised when the page came back as a bot challenge instead of content."""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off", "disabled"}


def enabled() -> bool:
    """Return whether browser page access is switched on."""
    mode = (os.environ.get("WISHLIST_BROWSER") or "selenium").strip().lower()
    if mode in {"0", "false", "no", "off", "disabled", "http", "urllib"}:
        return False
    override = _STATE.get("enabled")
    return True if override is None else bool(override)


def set_enabled(value: bool) -> None:
    """Enable or disable browser access for this process (persisted by the app)."""
    with _STATE_LOCK:
        _STATE["enabled"] = bool(value)


def _headless() -> bool:
    return _env_flag("WISHLIST_BROWSER_HEADLESS", True)


def _pool_size() -> int:
    try:
        return max(1, min(6, int(os.environ.get("WISHLIST_BROWSER_WORKERS", "3"))))
    except ValueError:
        return 3


def default_timeout() -> int:
    try:
        return max(5, min(120, int(os.environ.get("WISHLIST_BROWSER_TIMEOUT", "30"))))
    except ValueError:
        return 30


def status() -> dict[str, object]:
    """Small dict for the app's status bar and settings panel."""
    return {
        "enabled": enabled(),
        "network_policy": "public_initial_url_only",
        "network_policy_limitations": "Browser redirects, subresources, and DNS rebinding are not prevented by the initial URL check.",
        "running": _POOL.live_count(),
        "reason": str(_STATE.get("reason") or ""),
        "error": str(_STATE.get("error") or ""),
    }


# ---------------------------------------------------------------------------
# Browser discovery and creation
# ---------------------------------------------------------------------------


def _candidate_binaries() -> list[tuple[str, str]]:
    """Return (browser, path) pairs in preference order."""
    candidates: list[tuple[str, str]] = []
    explicit = (os.environ.get("WISHLIST_CHROME_BINARY") or "").strip().strip('"')
    if explicit and os.path.exists(explicit):
        candidates.append(("chrome", explicit))
    if os.name == "nt":
        roots = [
            os.environ.get("LOCALAPPDATA", ""),
            os.environ.get("PROGRAMFILES", ""),
            os.environ.get("PROGRAMFILES(X86)", ""),
        ]
        relatives = [
            ("chrome", r"Google\Chrome\Application\chrome.exe"),
            ("chrome", r"Chromium\Application\chrome.exe"),
            ("edge", r"Microsoft\Edge\Application\msedge.exe"),
        ]
        for root in roots:
            if not root:
                continue
            for browser, relative in relatives:
                path = os.path.join(root, relative)
                if os.path.exists(path):
                    candidates.append((browser, path))
    else:
        for browser, path in (
            ("chrome", "/usr/bin/google-chrome"),
            ("chrome", "/usr/bin/chromium"),
            ("chrome", "/usr/bin/chromium-browser"),
            ("chrome", "/snap/bin/chromium"),
            ("edge", "/usr/bin/microsoft-edge"),
            ("chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ):
            if os.path.exists(path):
                candidates.append((browser, path))
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for browser, path in candidates:
        lowered = path.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        unique.append((browser, path))
    return unique


_DRIVER_CACHE: dict[str, str] = {}
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+\.\d+$")


def detect_browser_version(binary: str) -> str:
    """Best-effort browser version, used to pick a matching driver."""
    if not binary:
        return ""
    folder = Path(binary).parent
    try:
        candidates = [
            child.name for child in folder.iterdir() if child.is_dir() and _VERSION_RE.match(child.name)
        ]
    except OSError:
        candidates = []
    if candidates:
        return sorted(candidates, key=lambda value: [int(part) for part in value.split(".")])[-1]
    if os.name == "nt":
        try:
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-Command",
                    f"(Get-Item '{binary}').VersionInfo.ProductVersion",
                ],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=_quiet_creation_flags(),
            )
            value = (result.stdout or "").strip()
            if value:
                return value
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def resolve_driver_path(driver_name: str = "chromedriver", browser_binary: str = "") -> str:
    """Find a WebDriver binary that matches the installed browser.

    A driver whose major version does not match the browser refuses to start with
    "This version of ChromeDriver only supports Chrome version N", so the
    installed browser version is detected first and a matching driver is
    downloaded and cached (``~/.wdm``).  An explicitly configured driver always
    wins, and Selenium Manager is used as a last resort.
    """
    explicit = (os.environ.get("WISHLIST_CHROMEDRIVER") or "").strip().strip('"')
    if explicit and os.path.exists(explicit):
        return explicit
    cached = _DRIVER_CACHE.get(driver_name)
    if cached and os.path.exists(cached):
        return cached

    version = detect_browser_version(browser_binary)
    try:
        if driver_name == "msedgedriver":
            from webdriver_manager.microsoft import EdgeChromiumDriverManager as Manager

            path = Manager().install()
        else:
            from webdriver_manager.chrome import ChromeDriverManager as Manager

            path = (
                Manager(driver_version=version).install()
                if version
                else Manager().install()
            )
        if path and os.path.exists(path):
            _DRIVER_CACHE[driver_name] = path
            return path
    except Exception:
        pass

    try:  # Selenium Manager (Selenium 4.11+)
        from selenium.webdriver.common.selenium_manager import SeleniumManager

        resolved = SeleniumManager().binary_paths([driver_name])
        resolved = resolved if isinstance(resolved, dict) else {}
        path = str(resolved.get("driver_path") or "")
        if path and os.path.exists(path):
            _DRIVER_CACHE[driver_name] = path
            return path
    except Exception:
        pass
    return ""


def _quiet_creation_flags() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


def _make_driver():
    """Create one headless WebDriver, or raise :class:`BrowserUnavailable`."""
    try:
        from selenium import webdriver  # noqa: F401  (import check)
    except Exception as exc:  # pragma: no cover - depends on the machine
        message = "Selenium is not installed. Run: python -m pip install selenium"
        with _STATE_LOCK:
            _STATE["error"] = message
        raise BrowserUnavailable(message) from exc

    binaries = _candidate_binaries()
    if not binaries:
        message = "No Chrome or Edge installation was found. Install Google Chrome, or set WISHLIST_CHROME_BINARY to a Chromium executable."
        with _STATE_LOCK:
            _STATE["error"] = message
        raise BrowserUnavailable(message)

    errors: list[str] = []
    for browser, path in binaries:
        try:
            driver = _build_driver(browser, path)
        except Exception as exc:  # pragma: no cover - depends on the machine
            errors.append(f"{os.path.basename(path)}: {str(exc)[:200]}")
            continue
        with _STATE_LOCK:
            _STATE["reason"] = f"{browser} · {os.path.basename(path)}"
            _STATE["error"] = ""
        return driver

    message = "Could not start a headless browser. " + " | ".join(errors[:3])
    with _STATE_LOCK:
        _STATE["error"] = message
    raise BrowserUnavailable(message)


def _build_driver(browser: str, binary: str):
    from selenium import webdriver

    if browser == "edge":
        from selenium.webdriver.edge.options import Options as EdgeOptions
        from selenium.webdriver.edge.service import Service as EdgeService

        options = EdgeOptions()
        service_class, driver_class = EdgeService, webdriver.Edge
        driver_class_name = "msedgedriver"
    else:
        from selenium.webdriver.chrome.options import Options as ChromeOptions
        from selenium.webdriver.chrome.service import Service as ChromeService

        options = ChromeOptions()
        service_class, driver_class = ChromeService, webdriver.Chrome
        driver_class_name = "chromedriver"

    options.binary_location = binary
    if _headless():
        options.add_argument("--headless=new")
    options.add_argument(f"--window-size={1366 if _headless() else 1280},{900 if _headless() else 800}")
    options.add_argument("--disable-gpu")
    if _env_flag("WISHLIST_BROWSER_NO_SANDBOX", False):
        options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--disable-background-networking")
    options.add_argument("--disable-background-timer-throttling")
    options.add_argument("--disable-renderer-backgrounding")
    options.add_argument("--disable-sync")
    options.add_argument("--disable-extensions")
    options.add_argument("--metrics-recording-only")
    options.add_argument("--mute-audio")
    options.add_argument("--no-first-run")
    options.add_argument("--no-default-browser-check")
    options.add_argument("--lang=en-US,en")
    options.add_argument(f"--user-agent={BROWSER_USER_AGENT}")
    options.add_argument("--blink-settings=imagesEnabled=false")
    options.add_experimental_option("excludeSwitches", ["enable-automation", "enable-logging"])
    options.add_experimental_option("useAutomationExtension", False)
    options.add_experimental_option(
        "prefs",
        {
            "profile.default_content_setting_values.notifications": 2,
            "profile.default_content_setting_values.geolocation": 2,
            "credentials_enable_service": False,
            "profile.password_manager_enabled": False,
            "intl.accept_languages": "en-US,en",
        },
    )
    options.page_load_strategy = "eager"

    driver_path = resolve_driver_path(driver_class_name, binary)
    service = service_class(executable_path=driver_path or None)
    creation_flags = _quiet_creation_flags()
    if creation_flags:
        try:
            service.creation_flags = creation_flags
        except Exception:
            pass
    try:
        service.log_output = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    except Exception:
        pass

    driver = driver_class(service=service, options=options)
    driver.set_page_load_timeout(default_timeout())
    driver.set_script_timeout(default_timeout())
    try:
        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument",
            {
                "source": (
                    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                    "window.chrome = window.chrome || {runtime: {}};"
                )
            },
        )
    except Exception:
        pass
    return driver


# ---------------------------------------------------------------------------
# Driver pool
# ---------------------------------------------------------------------------


class _DriverPool:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._idle: queue.Queue = queue.Queue()
        self._live = 0
        self._broken = False

    def live_count(self) -> int:
        with self._lock:
            return self._live

    def acquire(self, timeout: float = 45.0):
        if not enabled():
            raise BrowserUnavailable("Browser access is disabled.")
        timeout = option_research.remaining_timeout(timeout)
        deadline = time.monotonic() + (timeout if option_research.network_limited() else max(5.0, timeout))
        while True:
            try:
                driver = self._idle.get_nowait()
            except queue.Empty:
                with self._lock:
                    can_start = self._live < _pool_size() and not self._broken
                    if can_start:
                        self._live += 1
                if can_start:
                    try:
                        return _make_driver()
                    except Exception:
                        with self._lock:
                            self._live -= 1
                        raise
                if time.monotonic() >= deadline:
                    raise BrowserUnavailable("Timed out waiting for a free browser instance.")
                option_research.bounded_sleep(0.15)
                continue
            try:
                driver.current_url  # noqa: B018 - liveness probe
            except Exception:
                self._discard(driver)
                continue
            return driver

    def release(self, driver, healthy: bool = True) -> None:
        if driver is None:
            return
        if not healthy:
            self._discard(driver)
            return
        try:
            self._idle.put_nowait(driver)
        except queue.Full:  # pragma: no cover - unbounded queue
            self._discard(driver)

    def _discard(self, driver) -> None:
        with self._lock:
            self._live = max(0, self._live - 1)
        try:
            driver.quit()
        except Exception:
            pass

    def shutdown(self) -> None:
        while True:
            try:
                driver = self._idle.get_nowait()
            except queue.Empty:
                break
            self._discard(driver)


_POOL = _DriverPool()


def shutdown() -> None:
    """Close every browser in the pool."""
    _POOL.shutdown()


atexit.register(shutdown)


# ---------------------------------------------------------------------------
# Page fetching
# ---------------------------------------------------------------------------


def _looks_blocked(title: str, document: str, url: str = "") -> bool:
    lowered = (title or "").strip().lower()
    if lowered and any(marker in lowered for marker in _CHALLENGE_MARKERS):
        return True
    if len(document) < 400 or "<body" not in document.lower():
        return True
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    bare_hosts = {host, host.removeprefix("www."), "www." + host.removeprefix("www.")}
    if host and lowered in bare_hosts:
        # A page whose title is just the domain is an error/bot wall, not a product.
        return True
    if lowered and re.fullmatch(r"(?:www\.)?[a-z0-9-]+\.(?:com|net|org|co|shop|store)", lowered):
        # A bare domain title (e.g. "etsy.com") is a bot/error shell, not a product.
        return True
    head = document[:4000].lower()
    if len(document) < 3500 and any(marker in head for marker in _CHALLENGE_MARKERS):
        return True
    return False


def _cache_get(url: str) -> dict[str, str] | None:
    with _CACHE_LOCK:
        item = _CACHE.get(url)
        if not item:
            return None
        stored_at, payload = item
        if time.monotonic() - stored_at > CACHE_SECONDS:
            _CACHE.pop(url, None)
            return None
        return dict(payload)


def _cache_put(url: str, payload: dict[str, str]) -> None:
    with _CACHE_LOCK:
        if len(_CACHE) >= MAX_CACHE_ENTRIES:
            oldest = sorted(_CACHE.items(), key=lambda pair: pair[1][0])[:50]
            for key, _ in oldest:
                _CACHE.pop(key, None)
        _CACHE[url] = (time.monotonic(), dict(payload))


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def fetch_html(
    url: str,
    *,
    timeout: int | None = None,
    scroll: bool = True,
    use_cache: bool = True,
) -> dict[str, str]:
    """Render ``url`` in headless Chromium and return the page HTML.

    Returns ``{"html": ..., "url": ..., "title": ...}`` where ``url`` is the
    final URL after redirects.  Raises :class:`BrowserUnavailable` when no
    browser can run and :class:`BrowserBlocked` when a bot challenge is served.
    """
    _url_policy.require_public_http_url(url)
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only public HTTP and HTTPS pages can be fetched.")

    if use_cache:
        cached = _cache_get(url)
        if cached is not None:
            return cached

    from selenium.common.exceptions import TimeoutException, WebDriverException

    wait_seconds = option_research.remaining_timeout(float(timeout or default_timeout()))
    driver = _POOL.acquire(timeout=wait_seconds if option_research.network_limited() else wait_seconds + 30)
    healthy = True
    try:
        driver.set_page_load_timeout(option_research.remaining_timeout(wait_seconds))
        driver.set_script_timeout(option_research.remaining_timeout(wait_seconds))
        try:
            driver.get(url)
        except TimeoutException:
            # Long-polling analytics keep the load event open; the DOM is
            # usually usable by now, so read what is there.
            pass
        deadline = time.monotonic() + option_research.remaining_timeout(10.0)
        while time.monotonic() < deadline:
            try:
                readiness = driver.execute_script("return document.readyState")
            except WebDriverException:
                break
            if readiness in {"interactive", "complete"}:
                break
            option_research.bounded_sleep(0.2)
        if scroll:
            try:
                driver.execute_script(
                    "window.scrollTo(0, Math.min(document.body ? document.body.scrollHeight : 0, 2000));"
                )
                option_research.bounded_sleep(0.35)
                driver.execute_script("window.scrollTo(0, 0);")
            except WebDriverException:
                pass
        document = driver.page_source or ""
        final_url = driver.current_url or url
        title = driver.title or ""
    except WebDriverException as exc:
        healthy = False
        raise BrowserUnavailable(f"Browser error while loading {url}: {str(exc)[:200]}") from exc
    finally:
        _POOL.release(driver, healthy=healthy)

    if _looks_blocked(title, document, final_url):
        raise BrowserBlocked(f"{urllib.parse.urlsplit(url).hostname} served a bot challenge page.")

    payload = {"html": document, "url": final_url, "title": title}
    if use_cache:
        _cache_put(url, payload)
    return payload


def preflight() -> dict[str, object]:
    """Start one browser and return a status dict (used by the app's test button)."""
    if not enabled():
        return {"ok": False, "detail": "Browser access is turned off in settings."}
    try:
        driver = _POOL.acquire(timeout=60)
    except Exception as exc:
        return {"ok": False, "detail": str(exc)[:400]}
    _POOL.release(driver, healthy=True)
    info = status()
    return {
        "ok": True,
        "detail": f"Headless browser ready: {info.get('reason') or 'Chromium'}",
    }
