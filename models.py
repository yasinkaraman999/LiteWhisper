import requests

MODELS_URL = "https://openrouter.ai/api/v1/models"


def _price_per_million(tokens):
    """OpenRouter quotes prices per token as strings; the picker shows them
    per million tokens, which is the unit people actually compare."""
    try:
        return float(tokens) * 1_000_000
    except (TypeError, ValueError):
        return None


def _pricing(m):
    pricing = m.get("pricing") or {}
    return {
        "prompt_price": _price_per_million(pricing.get("prompt")),
        "completion_price": _price_per_million(pricing.get("completion")),
    }


def fetch_cloud_models(api_key):
    """Returns a list of {"id": ..., "name": ..., "prompt_price": ...,
    "completion_price": ...} for OpenRouter models that support audio
    transcription."""
    response = requests.get(
        MODELS_URL,
        params={"output_modalities": "transcription"},
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=15,
    )
    response.raise_for_status()
    data = response.json().get("data", [])
    return [
        {"id": m["id"], "name": m.get("name", m["id"]), **_pricing(m)}
        for m in data
    ]
