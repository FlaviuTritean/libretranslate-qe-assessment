"""Decoupled black-box HTTP contract tests for LibreTranslate POST /translate.

Focuses on enterprise request-contract and payload-boundary validation:
- Readiness and cold-start warm-up translation schema check
- Missing required fields (q, source, target) and empty text
- Malformed / non-object JSON payload rejection
- Unsupported language codes and unsupported format values
- Character-limit boundary enforcement (at-limit pass vs. over-limit reject)

Configuration (environment variables):
- LIBRETRANSLATE_URL: Base URL of the running instance (default: http://127.0.0.1:5000)
- LIBRETRANSLATE_CHAR_LIMIT: Configured server --char-limit (default: 500)
- LIBRETRANSLATE_WARMUP_TIMEOUT: Timeout in seconds for first model-loading request (default: 300)
- LIBRETRANSLATE_TIMEOUT: Timeout in seconds for standard HTTP requests (default: 15)
"""

import os
import time
import pytest
import requests


BASE_URL = os.getenv("LIBRETRANSLATE_URL", "http://127.0.0.1:5000").rstrip("/")
CHAR_LIMIT = int(os.getenv("LIBRETRANSLATE_CHAR_LIMIT", "500"))
WARMUP_TIMEOUT = float(os.getenv("LIBRETRANSLATE_WARMUP_TIMEOUT", "300"))
REQUEST_TIMEOUT = float(os.getenv("LIBRETRANSLATE_TIMEOUT", "15"))


def _assert_error_schema(response: requests.Response, expected_status: int = 400) -> dict:
    """Assert HTTP error status and standard LibreTranslate JSON error shape."""
    assert response.status_code == expected_status, (
        f"Expected HTTP {expected_status}, got {response.status_code}: {response.text}"
    )
    assert "application/json" in response.headers.get("Content-Type", "")
    body = response.json()
    assert isinstance(body, dict), f"Expected JSON object, got {type(body).__name__}"
    assert isinstance(body.get("error"), str) and body["error"].strip(), (
        f"Expected non-empty 'error' string in response body: {body}"
    )
    return body


def _assert_translate_success_schema(response: requests.Response) -> dict:
    """Assert HTTP 200 and translation response schema without asserting exact text."""
    assert response.status_code == 200, (
        f"Expected HTTP 200, got {response.status_code}: {response.text}"
    )
    assert "application/json" in response.headers.get("Content-Type", "")
    body = response.json()
    assert isinstance(body, dict), f"Expected JSON object, got {type(body).__name__}"
    assert isinstance(body.get("translatedText"), str) and body["translatedText"].strip(), (
        f"Expected non-empty string 'translatedText' in response: {body}"
    )
    return body


@pytest.fixture(scope="session", autouse=True)
def warmup_translation_service():
    """Verify /health and execute one warm-up translation so cold models finish loading."""
    deadline = time.monotonic() + 30.0
    last_err = None
    while time.monotonic() < deadline:
        try:
            health = requests.get(f"{BASE_URL}/health", timeout=5)
            if health.status_code == 200 and health.json().get("status") == "ok":
                break
        except requests.RequestException as exc:
            last_err = exc
        time.sleep(1.0)
    else:
        pytest.fail(f"LibreTranslate at {BASE_URL} did not become healthy in time: {last_err}")

    warmup_resp = requests.post(
        f"{BASE_URL}/translate",
        json={"q": "Hello world", "source": "en", "target": "es"},
        timeout=WARMUP_TIMEOUT,
    )
    _assert_translate_success_schema(warmup_resp)


def test_health_and_languages_contract():
    """GET /health and GET /languages expose valid service metadata schemas."""
    health = requests.get(f"{BASE_URL}/health", timeout=REQUEST_TIMEOUT)
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    langs = requests.get(f"{BASE_URL}/languages", timeout=REQUEST_TIMEOUT)
    assert langs.status_code == 200
    data = langs.json()
    assert isinstance(data, list) and len(data) >= 2
    for entry in data:
        assert isinstance(entry, dict)
        assert isinstance(entry.get("code"), str) and entry["code"]
        assert isinstance(entry.get("name"), str) and entry["name"]
        assert isinstance(entry.get("targets"), list)


def test_translate_valid_payload_schema():
    """Valid POST /translate request returns 200 and a non-empty translatedText string."""
    resp = requests.post(
        f"{BASE_URL}/translate",
        json={"q": "Enterprise translation gateway check", "source": "en", "target": "es"},
        timeout=REQUEST_TIMEOUT,
    )
    body = _assert_translate_success_schema(resp)
    assert set(body.keys()) >= {"translatedText"}


@pytest.mark.parametrize(
    ("payload", "missing_field"),
    [
        ({}, "q"),
        ({"source": "en", "target": "es"}, "q"),
        ({"q": "", "source": "en", "target": "es"}, "q"),
        ({"q": "Hello", "target": "es"}, "source"),
        ({"q": "Hello", "source": "en"}, "target"),
    ],
)
def test_translate_missing_required_fields_rejected(payload: dict, missing_field: str):
    """Missing or empty required fields must fail fast with HTTP 400 and error schema."""
    resp = requests.post(f"{BASE_URL}/translate", json=payload, timeout=REQUEST_TIMEOUT)
    body = _assert_error_schema(resp, expected_status=400)
    assert missing_field in body["error"].lower()


def test_translate_non_object_json_rejected():
    """Non-object JSON bodies (e.g. arrays) must be rejected with HTTP 400."""
    resp = requests.post(
        f"{BASE_URL}/translate",
        data="[]",
        headers={"Content-Type": "application/json"},
        timeout=REQUEST_TIMEOUT,
    )
    _assert_error_schema(resp, expected_status=400)


@pytest.mark.parametrize(
    "payload",
    [
        {"q": "Hello", "source": "xx", "target": "es"},
        {"q": "Hello", "source": "en", "target": "zz"},
        {"q": "Hello", "source": "en", "target": "es", "format": "xml"},
    ],
)
def test_translate_unsupported_language_or_format_rejected(payload: dict):
    """Unsupported language codes or text formats must return HTTP 400."""
    resp = requests.post(f"{BASE_URL}/translate", json=payload, timeout=REQUEST_TIMEOUT)
    _assert_error_schema(resp, expected_status=400)


def test_translate_char_limit_boundary():
    """Payloads at CHAR_LIMIT succeed; payloads at CHAR_LIMIT + 1 are rejected with HTTP 400."""
    # Construct deterministic ASCII text of exact length CHAR_LIMIT
    unit = "hello "
    at_limit_text = ((unit * ((CHAR_LIMIT // len(unit)) + 1))[:CHAR_LIMIT]).rstrip()
    if len(at_limit_text) < CHAR_LIMIT:
        at_limit_text = at_limit_text + ("x" * (CHAR_LIMIT - len(at_limit_text)))
    assert len(at_limit_text) == CHAR_LIMIT

    ok_resp = requests.post(
        f"{BASE_URL}/translate",
        json={"q": at_limit_text, "source": "en", "target": "es"},
        timeout=REQUEST_TIMEOUT,
    )
    _assert_translate_success_schema(ok_resp)

    over_limit_text = "a" * (CHAR_LIMIT + 1)
    err_resp = requests.post(
        f"{BASE_URL}/translate",
        json={"q": over_limit_text, "source": "en", "target": "es"},
        timeout=REQUEST_TIMEOUT,
    )
    body = _assert_error_schema(err_resp, expected_status=400)
    assert str(CHAR_LIMIT) in body["error"]
