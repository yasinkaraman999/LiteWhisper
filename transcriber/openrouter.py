import base64
import time
import unicodedata

import requests

import api_errors
from . import Transcriber

API_URL = "https://openrouter.ai/api/v1/audio/transcriptions"

# (connect, read) seconds. The read bound matters more than the connect one:
# when OpenRouter stops answering mid-request, an unbounded read leaves the
# overlay stuck on "Transcribing…" indefinitely, which reads as a freeze.
DEFAULT_TIMEOUT = (10, 30)


class OpenRouterTranscriber(Transcriber):
    def __init__(self, api_key: str, model: str, timeout=DEFAULT_TIMEOUT):
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.last_usage = None

    def transcribe(self, wav_bytes: bytes) -> str:
        if not self.api_key:
            raise ValueError("OpenRouter API key not set")

        audio_b64 = base64.b64encode(wav_bytes).decode("utf-8")
        # One retry, and only for a connection-level failure (a Wi-Fi blip,
        # a DNS hiccup). A dropped connection fails fast, so this costs ~1s;
        # read timeouts are not retried because that would double the wait
        # the user already sees on the overlay.
        response = None
        for attempt in (1, 2):
            try:
                response = requests.post(
                    API_URL,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={
                        "model": self.model,
                        "input_audio": {"data": audio_b64, "format": "wav"},
                    },
                    timeout=self.timeout,
                )
                break
            except requests.exceptions.ConnectionError as e:
                if attempt == 2:
                    raise RuntimeError(api_errors.describe(e)) from e
                time.sleep(1.0)
            except requests.RequestException as e:
                raise RuntimeError(api_errors.describe(e)) from e
        try:
            response.raise_for_status()
        except requests.HTTPError as e:
            raise api_errors.http_error(response.status_code, response.text) from e

        try:
            body = response.json()
        except ValueError as e:
            raise RuntimeError("OpenRouter returned an unreadable response.") from e
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            raise RuntimeError("OpenRouter returned an unexpected response.")
        self.last_usage = body.get("usage")
        # Normalized to a single canonical form (precomposed) so repeated
        # transcriptions of the same audio — as live dictation does — are
        # never one decomposed-vs-composed accent apart, which would
        # otherwise show up as bogus diffs around Turkish and other
        # diacritic letters.
        return unicodedata.normalize("NFC", body["text"])
