"""In-app feedback submission to the Stud.IPSync Cloudflare Worker (/api/feedback)."""

import os
import platform
import re

import requests


DEFAULT_FEEDBACK_ENDPOINT = "https://studipsync.gartensklave.de/api/feedback"
MIN_MESSAGE_LENGTH = 5
MAX_MESSAGE_LENGTH = 2500
MAX_LOG_EXCERPT_LENGTH = 3500

FEEDBACK_CATEGORIES = (
    ("feedback", "Feedback"),
    ("bug", "Bug"),
    ("idea", "Wunsch"),
)
VALID_CATEGORIES = {key for key, _label in FEEDBACK_CATEGORIES}

_USER_PATH_RE = re.compile(r"([A-Za-z]:\\Users\\)([^\\/\s]+)", re.IGNORECASE)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE)
_SECRET_KV_RE = re.compile(
    r"((?:password|passwort|token|secret|api[_-]?key)\s*[:=]\s*)([^\s,;\"']+)",
    re.IGNORECASE,
)


class FeedbackError(RuntimeError):
    """Raised when feedback validation or submission fails."""


def resolve_feedback_endpoint():
    """Return the configured feedback endpoint URL."""
    override = (os.environ.get("STUDIPSYNC_FEEDBACK_URL") or "").strip()
    return override or DEFAULT_FEEDBACK_ENDPOINT


def sanitize_log_excerpt(log_text, max_lines=25, max_chars=MAX_LOG_EXCERPT_LENGTH):
    """Return the last log lines with local user paths and secrets redacted."""
    if not isinstance(log_text, str) or not log_text.strip():
        return ""
    lines = [line.rstrip() for line in log_text.replace("\r\n", "\n").splitlines() if line.strip()]
    tail = "\n".join(lines[-max_lines:])
    tail = _USER_PATH_RE.sub(r"\1<user>", tail)
    tail = _BEARER_RE.sub(r"\1<redacted>", tail)
    tail = _SECRET_KV_RE.sub(r"\1<redacted>", tail)
    if len(tail) > max_chars:
        tail = "…\n" + tail[-(max_chars - 2):]
    return tail.strip()


def build_feedback_payload(
    message,
    category="feedback",
    selection=None,
    log_excerpt="",
    meta=None,
):
    """Validate and construct the JSON payload for /api/feedback."""
    clean_message = str(message or "").replace("\r\n", "\n").strip()
    if len(clean_message) < MIN_MESSAGE_LENGTH:
        raise FeedbackError(f"Bitte gib mindestens {MIN_MESSAGE_LENGTH} Zeichen ein.")
    if len(clean_message) > MAX_MESSAGE_LENGTH:
        clean_message = clean_message[:MAX_MESSAGE_LENGTH]

    cat = category if category in VALID_CATEGORIES else "feedback"
    clean_meta = dict(meta) if isinstance(meta, dict) else {}
    clean_meta.setdefault("platform", platform.platform())

    payload = {
        "category": cat,
        "message": clean_message,
        "website": "",
        "meta": clean_meta,
    }
    if isinstance(selection, dict) and selection:
        payload["selection"] = selection
    if isinstance(log_excerpt, str) and log_excerpt.strip():
        payload["logExcerpt"] = sanitize_log_excerpt(log_excerpt)
    return payload


def submit_feedback(
    message,
    category="feedback",
    selection=None,
    log_excerpt="",
    meta=None,
    endpoint=None,
    timeout=15,
):
    """Submit feedback to /api/feedback and return the parsed response dict."""
    payload = build_feedback_payload(
        message=message,
        category=category,
        selection=selection,
        log_excerpt=log_excerpt,
        meta=meta,
    )
    url = (endpoint or "").strip() or resolve_feedback_endpoint()
    app_version = str(payload["meta"].get("appVersion") or "unknown")

    try:
        response = requests.post(
            url,
            json=payload,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": f"StudIPSync/{app_version}",
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise FeedbackError("Fehler beim Senden. Bist du online?") from exc

    try:
        data = response.json()
    except ValueError:
        data = {}

    if not response.ok or not isinstance(data, dict) or not data.get("ok"):
        server_error = data.get("error") if isinstance(data, dict) else None
        raise FeedbackError(server_error or "Meldung konnte nicht gesendet werden.")

    return {
        "ok": True,
        "issueNumber": data.get("issueNumber"),
    }
