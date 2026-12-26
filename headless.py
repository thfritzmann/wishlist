"""Windowless research runs for the scheduler and the command line.

``WishlistResearcher.exe --headless --input wishlist.md`` (or
``python wishlist_app.py --headless ...``) runs the normal pipeline without
opening a window, writes the updated Markdown, records price history, and can
publish to Joplin and ping Telegram.  Everything is logged to
``%APPDATA%/WishlistResearcher/scheduled-runs.log``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import notifications
import price_history
import wishlist_app as app

PROVIDERS = {
    "web": app.MODE_WEB,
    "local": app.MODE_LOCAL,
    "openai": app.MODE_OPENAI,
    "nvidia": app.MODE_NVIDIA,
}


def log_path() -> Path:
    return app.config_path().parent / "scheduled-runs.log"


def log(message: str, *, quiet: bool = False) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}"
    if not quiet:
        try:
            print(line, flush=True)
        except (AttributeError, OSError, ValueError):
            # A windowed (no-console) build has sys.stdout = None; the log file
            # below is the real destination in that case.
            pass
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="WishlistResearcher",
        description="Run wishlist research without opening a window.",
    )
    parser.add_argument("--track-history", action="store_true", help="check the saved History watchlist without AI")
    parser.add_argument("--force", action="store_true", help="check tracked prices again today")
    parser.add_argument("--headless", action="store_true", help="required to run without the UI")
    parser.add_argument("--input", required=False, help="Markdown or link list to research")
    parser.add_argument("--out", help="output Markdown path (default: <input>-researched.md)")
    parser.add_argument("--provider", choices=sorted(PROVIDERS), help="override the saved provider")
    parser.add_argument("--model", help="override the saved model")
    parser.add_argument("--zip", dest="zipcode", help="delivery ZIP code")
    parser.add_argument("--tax", help="sales-tax rate in percent")
    parser.add_argument("--location", help="search area, for example 'Chicago, Illinois'")
    parser.add_argument("--joplin", action="store_true", help="publish the result to Joplin")
    parser.add_argument("--notify", action="store_true", help="send a Telegram summary")
    parser.add_argument("--check", action="store_true", help="print the resolved configuration and exit")
    parser.add_argument("--quiet", action="store_true", help="log to the file only")
    return parser


def resolve_settings(args) -> dict:
    settings = dict(app.load_settings())
    settings.setdefault('telegram_daily_summary', True)
    provider = PROVIDERS.get((args.provider or "").lower()) or settings.get("research_method") or app.MODE_WEB
    if provider not in PROVIDERS.values():
        provider = app.MODE_WEB
    model = args.model or ""
    if not model:
        saved = {
            app.MODE_OPENAI: settings.get("openai_model", ""),
            app.MODE_NVIDIA: settings.get("nvidia_model", app.NVIDIA_MODEL_DEFAULT),
            app.MODE_LOCAL: settings.get("local_model", app.LOCAL_MODEL_DEFAULT),
            app.MODE_WEB: "",
        }
        model = saved.get(provider, "")
    return {
        "settings": settings,
        "provider": provider,
        "model": model,
        "zipcode": args.zipcode or settings.get("zipcode", "60646"),
        "tax": args.tax or settings.get("tax_rate", "10.5"),
        "location": args.location or settings.get("location", "Chicago, Illinois"),
        "pipeline": app.DEFAULT_PIPELINE,
        "local_base_url": settings.get("local_base_url", app.LOCAL_BASE_URL_DEFAULT),
        "local_api_key": settings.get("local_api_key", ""),
        "browser_enabled": bool(settings.get("browser_enabled", True)),
    }


def api_key_for(provider: str, settings: dict) -> str:
    """Environment first, then Windows Credential Manager, then local settings."""
    if provider == app.MODE_OPENAI:
        return os.environ.get("OPENAI_API_KEY", "").strip() or notifications.load_secret("openai-api-key")
    if provider == app.MODE_NVIDIA:
        return os.environ.get("NVIDIA_API_KEY", "").strip() or notifications.load_secret("nvidia-api-key")
    if provider == app.MODE_LOCAL:
        return settings.get("local_api_key", "")
    return ""


def output_path(args, source: Path) -> Path:
    if args.out:
        return Path(args.out)
    return source.with_name(f"{source.stem}-researched.md")


def run(args) -> int:
    quiet = bool(args.quiet)
    if getattr(args, "track_history", False):
        import price_tracking
        if args.check:
            try:
                print(json.dumps(price_tracking.inspect_status(), sort_keys=True))
            except (OSError, AttributeError, ValueError):
                pass
            return 0
        settings = dict(app.load_settings())
        settings.setdefault('telegram_daily_summary', True)
        result = price_tracking.run_daily(force=bool(args.force), settings=settings,
                                          catalog_stats=app.catalog_stats)
        log(result["status"], quiet=quiet)
        return 1 if result["errors"] else 0
    config = resolve_settings(args)
    provider = config["provider"]
    settings = config["settings"]
    app.wishlist_browser.set_enabled(config.get("browser_enabled", bool(settings.get("browser_enabled", True))))
    if args.check:
        log(f"provider={provider}", quiet=quiet)
        log(f"model={config['model'] or '(default)'}", quiet=quiet)
        log(f"zip={config['zipcode']} tax={config['tax']} location={config['location']}", quiet=quiet)
        log(f"input={args.input or '(none)'}", quiet=quiet)
        log(f"history={price_history.default_db_path()}", quiet=quiet)
        log(f"page_fetch={'browser' if app.wishlist_browser.enabled() else 'http'}", quiet=quiet)
        log(f"joplin={'on' if args.joplin else 'off'} telegram={'on' if args.notify else 'off'}", quiet=quiet)
        return 0 if args.input else 2

    if not args.input:
        log("No --input file was given.", quiet=quiet)
        return 2
    source = Path(args.input).expanduser()
    try:
        markdown = source.read_text(encoding="utf-8-sig")
    except OSError as exc:
        log(f"Could not read {source}: {exc}", quiet=quiet)
        return 2
    if not app.source_product_urls(markdown):
        log(f"No product links were found in {source.name}.", quiet=quiet)
        return 2

    api_key = api_key_for(provider, settings)
    progress = (lambda message: log(str(message), quiet=quiet)) if not quiet else None
    started = datetime.now()
    log(f"Starting {provider} run for {source.name}", quiet=quiet)
    try:
        if provider == app.MODE_OPENAI:
            output = app.run_research(api_key, config["model"], config["zipcode"], str(config["tax"]),
                                      config["location"], config["pipeline"], markdown, progress=progress)
        elif provider == app.MODE_NVIDIA:
            output = app.run_nvidia_research(api_key, config["model"], config["zipcode"], str(config["tax"]),
                                             config["location"], config["pipeline"], markdown, progress=progress)
        elif provider == app.MODE_LOCAL:
            output = app.run_local_research(api_key, config["model"], config["local_base_url"],
                                            config["zipcode"], str(config["tax"]), config["location"],
                                            config["pipeline"], markdown, progress=progress)
        else:
            output, warnings = app.run_public_web_research(
                markdown, config["zipcode"], str(config["tax"]), config["location"]
            )
            for warning in warnings:
                log(f"note: {warning}", quiet=quiet)
    except Exception as exc:
        log(f"Research failed: {exc}", quiet=quiet)
        return 1

    target = output_path(args, source)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(output.rstrip() + "\n", encoding="utf-8")
    except OSError as exc:
        log(f"Could not write {target}: {exc}", quiet=quiet)
        return 1

    warnings = app.validate_markdown(markdown, output)
    coverage = app.option_coverage(output)
    try:
        saved = price_history.record_run(
            app.history_points(output, markdown),
            provider=provider,
            source_name=source.name,
        )
        log(f"History: {saved['points']} points across {saved['products']} product(s)", quiet=quiet)
    except Exception as exc:
        log(f"History could not be saved: {exc}", quiet=quiet)

    log(f"Wrote {target}", quiet=quiet)
    log(f"{coverage['products']} product(s); {coverage['same']} same-product and "
        f"{coverage['alternative']} alternative option(s); {len(warnings)} validation note(s)", quiet=quiet)
    for warning in warnings:
        log(f"warning: {warning}", quiet=quiet)

    if args.joplin:
        try:
            notebook = settings.get("joplin_notebook", app.JOPLIN_DEFAULT_NOTEBOOK)
            versions = settings.get("joplin_versions", {})
            versions = versions if isinstance(versions, dict) else {}
            note, title, notebook_item = app.publish_markdown_to_joplin(
                settings.get("joplin_url", app.JOPLIN_DEFAULT_URL),
                settings.get("joplin_token", ""),
                notebook,
                source.stem,
                output,
                versions,
            )
            settings["joplin_versions"] = versions
            app.save_settings(settings)
            log(f"Joplin: created '{title}' in {notebook_item.get('title', notebook)}", quiet=quiet)
        except Exception as exc:
            log(f"Joplin publish failed: {exc}", quiet=quiet)
        try:
            notebook = settings.get("joplin_notebook", app.JOPLIN_DEFAULT_NOTEBOOK)
            alternates = app.alternates_from_research(output, app._research_context_for(output))
            alt = app.sync_and_persist_alternatives(
                settings.get("joplin_url", app.JOPLIN_DEFAULT_URL),
                settings.get("joplin_token", ""),
                notebook,
                alternates,
            )
            if alt.get("status") and alt.get("status") != "skipped":
                log("Joplin: " + str(alt.get("status")), quiet=quiet)
        except Exception as exc:
            log(f"Wishlist alternatives update failed: {exc}", quiet=quiet)

    if args.notify:
        try:
            notifications.notify_research_complete(
                app.notifications.load_secret(app.TELEGRAM_SECRET_NAME),
                settings.get("telegram_chat_id", app.TELEGRAM_CHAT_DEFAULT),
                product_count=coverage["products"],
                sections=len([line for line in output.splitlines() if line.startswith("## ")]),
                warnings=len(warnings),
                provider=provider,
            )
            log("Telegram summary sent", quiet=quiet)
        except Exception as exc:
            log(f"Telegram notification failed: {exc}", quiet=quiet)

    log(f"Finished in {(datetime.now() - started).seconds}s", quiet=quiet)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.headless:
        return 2
    return run(args)
