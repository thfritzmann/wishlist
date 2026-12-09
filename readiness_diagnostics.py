"""Check local model discovery and a self-contained headless-rendering fixture.

This does not research a wishlist, contact retailers, publish notes, or notify.
Browser startup may use the application's normal official driver resolution.
"""
from __future__ import annotations

import argparse
import json
import platform
import urllib.parse

FIXTURE_URL = "https://example.com/products/wishlist-readiness-fixture"
FIXTURE_HTML = """<!doctype html><html><head><title>Wishlist Diagnostic Widget</title>
<script type="application/ld+json">{"@type":"Product","name":"Wishlist Diagnostic Widget",
"url":"https://example.com/products/wishlist-readiness-fixture","gtin14":"00012345678905",
"offers":{"@type":"Offer","price":"12.34","priceCurrency":"USD",
"availability":"https://schema.org/InStock"}}</script></head><body>
<div id="diagnostic-ready">waiting</div>
<script>document.getElementById('diagnostic-ready').textContent='rendered';</script>
<p>This is a generated diagnostic fixture, not a real retailer or purchasable offer.
It intentionally contains enough markup to exercise the rendered structured-data parser.
No image, stylesheet, frame, tracking pixel or external script is requested.</p>
</body></html>"""


def check_model(base_url: str) -> dict:
    import wishlist_app as app

    parsed = urllib.parse.urlsplit(base_url)
    safe_url = urllib.parse.urlunsplit((parsed.scheme, parsed.hostname or "",
                                       parsed.path, "", ""))
    if parsed.port:
        host = parsed.hostname or ""
        safe_host = f"[{host}]" if ":" in host else host
        safe_url = urllib.parse.urlunsplit((parsed.scheme, f"{safe_host}:{parsed.port}", parsed.path, "", ""))
    try:
        # Read any existing optional credential only into the transport, never output.
        settings = app.load_settings()
        models = app.local_list_models(base_url, str(settings.get("local_api_key") or ""), timeout=10)
        return {"ok": True, "base_url": safe_url, "models": models,
                "scope": "model listing only; generation and loaded context not verified"}
    except Exception as exc:
        # Do not print transport exceptions that might contain a URL credential.
        code = getattr(exc, "code", None)
        return {"ok": False, "base_url": safe_url, "error_type": type(exc).__name__,
                "http_status": code,
                "scope": "model listing failed; no inference attempted"}


def check_completion(base_url: str, model_id: str) -> dict:
    """Exercise LOCAL response handling using only a product-free greeting."""
    import dataclasses
    import local_runtime
    import wishlist_app as app

    try:
        base = local_runtime.validate_base_url(base_url)
        if not model_id.strip():
            raise ValueError("An explicit model ID is required")
        settings = app.load_settings()
        config = dataclasses.replace(local_runtime.RuntimeConfig.from_sources(settings), tools_enabled=False)
        answer = local_runtime.run_chat(
            endpoint=base + "/chat/completions",
            api_key=str(settings.get("local_api_key") or ""), model=model_id.strip(),
            messages=[{"role": "system", "content": "Follow the user instruction briefly."},
                      {"role": "user", "content": "Reply with only OK."}],
            tools=[], execute_tool=lambda *args: {"error": "No diagnostic tools available"},
            product_count=1, config=config,
        )
        return {"ok": answer.strip().strip(".!").upper() == "OK", "model_id": model_id,
                "final_text_received": bool(answer.strip()),
                "context_tokens_configured": config.context_tokens,
                "output_tokens_configured": config.output_tokens,
                "scope": "product-free LOCAL generation only; retailer/tool research not performed"}
    except Exception as exc:
        return {"ok": False, "error_type": type(exc).__name__,
                "error_kind": getattr(exc, "kind", None),
                "scope": "product-free generation failed; no wishlist research performed"}


def check_browser() -> dict:
    import wishlist_browser as browser
    import web_research as research

    driver = None
    try:
        driver = browser._POOL.acquire(timeout=60)
        driver.get("data:text/html;charset=utf-8," + urllib.parse.quote(FIXTURE_HTML))
        rendered = driver.execute_script("return document.getElementById('diagnostic-ready').textContent")
        parser = research._ProductPageParser()
        parser.feed(driver.page_source)
        product = research._extract_jsonld(parser, "Wishlist Diagnostic Widget", FIXTURE_URL)
        price_ok = (float(product.get("price_value") or 0) == 12.34
                    and product.get("currency") == "USD")
        capabilities = getattr(driver, "capabilities", {}) or {}
        return {"ok": rendered == "rendered" and price_ok,
                "startup_ok": True, "javascript_ok": rendered == "rendered",
                "structured_price_ok": price_ok,
                "browser": capabilities.get("browserName", ""),
                "browser_version": capabilities.get("browserVersion", ""),
                "scope": "generated data-URI fixture only; retailer access not tested",
                "network_policy": browser.status().get("network_policy", "unspecified")}
    except Exception as exc:
        return {"ok": False, "error_type": type(exc).__name__,
                "detail": str(exc)[:400], "scope": "startup/rendering diagnostic failed"}
    finally:
        if driver is not None:
            browser._POOL.release(driver, healthy=False)
        browser.shutdown()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", action="store_true")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--completion", action="store_true")
    parser.add_argument("--model-id", default="")
    parser.add_argument("--base-url", default="http://localhost:1235/v1")
    args = parser.parse_args(argv)
    if not args.model and not args.browser and not args.completion:
        parser.error("Choose --model, --browser, or --completion")
    if args.completion and not args.model_id:
        parser.error("--completion requires --model-id")
    result = {"platform": platform.system(), "live_wishlist_test_performed": False}
    if args.model:
        result["model"] = check_model(args.base_url)
    if args.completion:
        result["completion"] = check_completion(args.base_url, args.model_id)
    if args.browser:
        result["browser"] = check_browser()
    print(json.dumps(result, indent=2))
    return 0 if all(value.get("ok") for value in result.values() if isinstance(value, dict)) else 2


if __name__ == "__main__":
    raise SystemExit(main())
