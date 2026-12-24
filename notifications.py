"""Secret storage and Telegram notifications.

Secrets (API keys, bot tokens) live in the Windows Credential Manager through
keyring when it is available, with a clearly-marked local fallback file so the
app still works on machines without a keyring backend.

Telegram notifications are deliberately locked down: the bot only ever sends to
an allow-listed chat, never polls for incoming updates, and therefore cannot be
used to talk to anyone else.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SERVICE_NAME = "WishlistResearcher"
TELEGRAM_API = "https://api.telegram.org"

# The only chat this app may write to unless the user extends the allow-list.
DEFAULT_ALLOWED_CHAT_IDS: tuple[str, ...] = ("9250414461",)

MAX_MESSAGE_CHARS = 3900
_MIN_INTERVAL_SECONDS = 1.5

_lock = threading.Lock()
_last_sent = 0.0


# ---------------------------------------------------------------------------
# Secret storage
# ---------------------------------------------------------------------------


def _fallback_file() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / SERVICE_NAME / "secrets.json"


def _keyring():
    try:
        import keyring  # noqa: PLC0415

        backend = keyring.get_keyring()
        if backend.__class__.__name__.lower().startswith("fail"):
            return None
        return keyring
    except Exception:
        return None


def save_secret(name: str, value: str) -> str:
    """Store value under name. Returns the storage location used."""
    value = (value or "").strip()
    if not value:
        return delete_secret(name) or "empty"
    store = _keyring()
    if store is not None:
        try:
            store.set_password(SERVICE_NAME, name, value)
            _remove_fallback(name)
            return "Windows Credential Manager"
        except Exception:
            pass
    path = _fallback_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, str] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = {str(key): str(item) for key, item in raw.items()}
        except (OSError, json.JSONDecodeError):
            data = {}
    data[name] = value
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return str(path)


def load_secret(name: str) -> str:
    store = _keyring()
    if store is not None:
        try:
            value = store.get_password(SERVICE_NAME, name)
            if value:
                return value
        except Exception:
            pass
    path = _fallback_file()
    if not path.exists():
        return ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if isinstance(raw, dict):
        return str(raw.get(name, "") or "")
    return ""


def delete_secret(name: str) -> str:
    removed = "none"
    store = _keyring()
    if store is not None:
        try:
            store.delete_password(SERVICE_NAME, name)
            removed = "Windows Credential Manager"
        except Exception:
            pass
    _remove_fallback(name)
    return removed


def _remove_fallback(name: str) -> None:
    path = _fallback_file()
    if not path.exists():
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if isinstance(raw, dict) and name in raw:
        raw.pop(name)
        try:
            path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        except OSError:
            pass


def secret_backend() -> str:
    return "Windows Credential Manager" if _keyring() is not None else str(_fallback_file())


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------


def allowed_chat_ids() -> set[str]:
    allowed = set(DEFAULT_ALLOWED_CHAT_IDS)
    extra = (os.environ.get("WISHLIST_TELEGRAM_CHAT_ALLOWLIST") or "").strip()
    for item in extra.replace(";", ",").split(","):
        item = item.strip()
        if item:
            allowed.add(item)
    return allowed


def _api(token: str, method: str, payload: dict[str, str] | None = None, timeout: int = 15) -> dict:
    token = (token or "").strip()
    if not token:
        raise ValueError("A Telegram bot token is required.")
    url = f"{TELEGRAM_API}/bot{token}/{method}"
    data = urllib.parse.urlencode(payload or {}).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"Telegram returned HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"Could not reach Telegram: {exc}") from exc


def bot_identity(token: str) -> dict:
    """Return the bot's own user record (used by the test button)."""
    payload = _api(token, "getMe")
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("description") or "Telegram rejected the bot token."))
    return payload.get("result", {})


def send_message(token: str, chat_id: str, text: str, *, timeout: int = 15) -> dict:
    """Send one plain-text message to an allow-listed chat."""
    global _last_sent
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        raise ValueError("A Telegram chat ID is required.")
    if chat_id not in allowed_chat_ids():
        raise PermissionError(
            f"Refusing to send to chat {chat_id}. This app only writes to its allow-listed chat."
        )
    body = (text or "").strip()
    if not body:
        raise ValueError("The notification text was empty.")
    if len(body) > MAX_MESSAGE_CHARS:
        body = body[: MAX_MESSAGE_CHARS - 3].rstrip() + "..."
    with _lock:
        wait = _MIN_INTERVAL_SECONDS - (time.monotonic() - _last_sent)
        if wait > 0:
            time.sleep(wait)
        payload = _api(
            token,
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": body,
                "disable_web_page_preview": "true",
                "disable_notification": "false",
            },
            timeout=timeout,
        )
        _last_sent = time.monotonic()
    if not payload.get("ok"):
        raise RuntimeError(str(payload.get("description") or "Telegram rejected the message."))
    return payload.get("result", {})


def test_notification(token: str, chat_id: str) -> str:
    """Send a test message and return a short success description."""
    bot = bot_identity(token)
    send_message(
        token,
        chat_id,
        "Wishlist Researcher test notification.\n"
        "If you can read this, price-drop and research alerts are wired up correctly.\n"
        f"Bot: @{bot.get('username', 'unknown')} · chat {chat_id}",
    )
    return f"Test message sent to chat {chat_id} from @{bot.get('username', 'bot')}."


def notify_research_complete(
    token: str,
    chat_id: str,
    *,
    product_count: int,
    sections: int,
    warnings: int,
    provider: str,
    joplin_status: str = "",
) -> None:
    lines = [
        "Wishlist research finished",
        f"Provider: {provider}",
        f"Products: {product_count}",
        f"Sections: {sections}",
        f"Validation notes: {warnings}",
    ]
    status = str(joplin_status or "").strip()
    if status:
        lines.append(f"Joplin: {status}")
    send_message(token, chat_id, "\n".join(lines))


def notify_update_available(token: str, chat_id: str, version: str) -> None:
    send_message(token, chat_id, f"A new Wishlist Researcher release is available: {version}")
