"""Verify a packaged app without settings, model calls, or product research."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

RESOURCES = ("VERSION", "research_pipeline.md", "online_marketplace_library.md",
             "assets/wishlist.ico", "assets/wishlist-48.png")


def _build_failure(exc: Exception) -> dict:
    # These errors come only from packaged-file/import checks, never settings.
    detail = re.sub(r"https?://\S+", "[URL]", str(exc))[:300]
    return {"ok": False, "error_type": type(exc).__name__, "detail": detail}


def _core_modules() -> list[str]:
    # Literal imports are also the frozen bundle's dependency contract.
    import chart
    import companion_desktop
    import companion_server
    from cryptography import x509
    import headless
    import idle_discovery
    import keyring
    import local_runtime
    import marketplace_library
    import notifications
    import option_research
    import price_history
    import product_url_policy
    import readiness_diagnostics
    import research_progress
    import repo_config
    import scheduler
    import selenium
    import similar_identity
    import site_catalog
    import source_price_checks
    import telegram_format
    import webdriver_manager
    import web_research
    import wishlist_browser

    return [module.__name__ for module in (
        chart, companion_desktop, companion_server, x509,
        headless, idle_discovery, keyring, local_runtime, marketplace_library, notifications,
        option_research, price_history, product_url_policy, readiness_diagnostics,
        repo_config, research_progress, scheduler, selenium, similar_identity, site_catalog,
        source_price_checks, telegram_format, webdriver_manager, web_research, wishlist_browser,
    )]


def _selenium_manager_path() -> Path:
    import selenium
    from selenium.webdriver.common.selenium_manager import SeleniumManager

    # Resolve only: binary_paths() would execute Manager and may download drivers.
    manager = Path(SeleniumManager._get_binary()).resolve()
    package = Path(selenium.__file__).resolve().parent
    if not manager.is_relative_to(package):
        raise ValueError("Selenium Manager must be bundled inside the selenium package")
    return manager


def verify(*, browser: bool = False) -> dict:
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    result = {"ok": False, "frozen": bool(getattr(sys, "frozen", False)),
              "scope": "packaged resources/imports; optional generated browser fixture only",
              "model_calls": False, "settings_read": False, "product_research": False,
              "resources": {}}
    checks = []
    for name in RESOURCES:
        try:
            data = (root / name).read_bytes()
            ok = bool(data.strip())
            result["resources"][name] = {"ok": ok, "sha256": hashlib.sha256(data).hexdigest()}
            if name == "VERSION":
                result["version"] = data.decode("utf-8").strip()
                ok = ok and bool(re.fullmatch(r"\d+\.\d+\.\d+", result["version"]))
                result["resources"][name]["ok"] = ok
        except (OSError, UnicodeError) as exc:
            ok = False
            result["resources"][name] = {"ok": False, "error_type": type(exc).__name__}
        checks.append(ok)
    try:
        result["core_imports"] = {"ok": True, "modules": _core_modules()}
    except Exception as exc:
        result["core_imports"] = _build_failure(exc)
    checks.append(result["core_imports"]["ok"])
    try:
        manager = _selenium_manager_path()
        result["selenium_manager"] = {"ok": manager.is_file() and manager.stat().st_size > 0,
                                      "filename": manager.name}
    except Exception as exc:
        result["selenium_manager"] = _build_failure(exc)
    checks.append(result["selenium_manager"]["ok"])
    if browser:
        try:
            import readiness_diagnostics

            result["browser"] = readiness_diagnostics.check_browser()
        except Exception as exc:
            result["browser"] = {"ok": False, "error_type": type(exc).__name__}
        checks.append(bool(result["browser"].get("ok")))
    result["ok"] = all(checks)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-build", action="store_true")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = verify(browser=args.browser)
    except Exception as exc:
        result = _build_failure(exc)
    try:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    except OSError:
        return 2
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
