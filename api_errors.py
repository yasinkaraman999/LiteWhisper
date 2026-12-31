"""Human-readable text for API/network failures.

A raw requests exception ("HTTPSConnectionPool(host='openrouter.ai', port=443): "
"Max retries exceeded…") or a 402 response body is unreadable in a menu-bar
notification, and an ordinary offline moment then looks like the app has hung
or crashed. Every user-facing error goes through `describe()` or `http_error()`
instead.
"""

import requests


def http_error(status, detail=""):
    """A RuntimeError carrying a short, actionable message for an HTTP status."""
    if status == 401:
        message = "OpenRouter rejected the API key (401). Check it in Settings."
    elif status == 402:
        message = "OpenRouter credits are exhausted (402). Top up or switch to a local model."
    elif status == 403:
        message = "OpenRouter refused the request (403)."
    elif status == 404:
        message = "That model was not found on OpenRouter (404)."
    elif status == 429:
        message = "OpenRouter rate limit reached (429). Wait a moment and try again."
    elif 500 <= status < 600:
        message = f"OpenRouter is having server trouble ({status}). Try again shortly."
    else:
        snippet = (detail or "").strip().replace("\n", " ")[:120]
        message = f"OpenRouter returned an error ({status})"
        if snippet:
            message += f": {snippet}"
    return RuntimeError(message)


def describe(error):
    """Short text for any exception raised while talking to OpenRouter."""
    if isinstance(error, requests.exceptions.Timeout):
        return "OpenRouter did not respond in time. Check your connection and try again."
    if isinstance(error, requests.exceptions.ConnectionError):
        return "No internet connection."
    if isinstance(error, requests.exceptions.RequestException):
        return "Network error. Check your connection."
    text = str(error).strip()
    return text or error.__class__.__name__
