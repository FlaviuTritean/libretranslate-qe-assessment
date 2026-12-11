# LibreTranslate Enterprise QE Assessment

This repository contains a reproducible local LibreTranslate setup, a decoupled black-box HTTP contract test suite, and an architectural brief for operating LibreTranslate as an internal multi-tenant translation gateway.

---

## Phase 1: Environment & Tooling

### Prerequisites
- **OS:** Windows 10/11 (PowerShell 5.1+)
- **Python:** 3.14.3 (or Python 3.10+)
- **Network access on first startup:** Required to download Argos Translate language models (`en` <-> `es`) into the workspace-local `.lt_data/` directory.

### Installation
```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

### Startup Command & Configuration
Start LibreTranslate bound locally with a constrained language pair (`en,es`) and an explicit character boundary (`--char-limit 500`):

```powershell
.\scripts\start-libretranslate.ps1
```

Equivalent direct command (with workspace-isolated data/cache directories):
```powershell
$env:XDG_DATA_HOME   = "$PWD\.lt_data\data"
$env:XDG_CONFIG_HOME = "$PWD\.lt_data\config"
$env:XDG_CACHE_HOME  = "$PWD\.lt_data\cache"

.\.venv\Scripts\libretranslate.exe `
  --host 127.0.0.1 `
  --port 5000 `
  --load-only en,es `
  --char-limit 500 `
  --disable-web-ui
```

- **Base URL:** `http://127.0.0.1:5000`
- **Health endpoint:** `GET http://127.0.0.1:5000/health`
- **Model initialization note:** On a cold environment, startup downloads and indexes the `en`/`es` Argos models (~412 MB), and the first `POST /translate` request triggers lazy model loading into memory. The test suite handles this via a session-scoped warm-up fixture with a configurable `LIBRETRANSLATE_WARMUP_TIMEOUT` (default `300` seconds).

---

## Phase 2: Black-Box HTTP Contract Test

The test suite in [tests/test_translate_contract.py](tests/test_translate_contract.py) is completely decoupled from LibreTranslate internals and communicates solely over HTTP.

### Focused Enterprise Gap: Input Contract & Payload Boundary Validation (`POST /translate`)
- **Readiness & cold-start warm-up:** Polls `GET /health` and performs one warm-up translation (`en` -> `es`) with a generous timeout before executing strict assertions.
- **Metadata schemas:** Validates `GET /health` and `GET /languages` JSON response structures.
- **Translation response schema:** Asserts HTTP `200`, `application/json`, and a non-empty string `translatedText` field without asserting exact translated text.
- **Required-field & malformed payload validation:** Asserts HTTP `400` and `{"error": "<message>"}` when `q`, `source`, or `target` is missing/empty, or when the JSON body is not an object (`[]`).
- **Unsupported language / format validation:** Asserts HTTP `400` and error schema for unsupported language codes (`xx`, `zz`) and unsupported `format` (`xml`).
- **Character-limit boundary:** Asserts a payload of exact length `LIBRETRANSLATE_CHAR_LIMIT` (`500`) succeeds (`200`) while `LIBRETRANSLATE_CHAR_LIMIT + 1` (`501`) is rejected (`400`) with an error referencing the limit.

### Running the Tests
```powershell
$env:LIBRETRANSLATE_URL = "http://127.0.0.1:5000"
$env:LIBRETRANSLATE_CHAR_LIMIT = "500"
.\.venv\Scripts\pytest.exe -v
```

---

## Architectural Brief

### 1. Production Deployment (Kubernetes Multi-Replica Risks & Safeguards)

Deploying LibreTranslate across multiple Kubernetes replicas behind a LoadBalancer introduces several failure modes if default single-node settings are kept:

| Area | Risk / Failure Mode | Recommended Safeguard |
| :--- | :--- | :--- |
| **Shared State, API Keys & Rate Limits** | By default, LibreTranslate keeps rate-limit buckets (`memory://`), flood/ban state (`storage.py`), and API keys (`api_keys.db` SQLite) local to each pod. Traffic round-robining across $N$ replicas multiplies effective quotas by $N$, lets banned clients evade bans on other pods, and causes API key drift or SQLite lock contention. | Configure centralized Redis for `--req-limit-storage` and `--shared-storage`, replace local SQLite with `--api-keys-remote` (or enforce tenant auth, quotas, and rate limiting upstream at an API Gateway / Envoy layer), and enable `--trust-forwarded-for` only behind a trusted Ingress that strips spoofed headers. |
| **Model Initialization & Readiness** | Downloading models at pod startup causes multi-minute delays, GitHub/mirror rate-limit failures during autoscaling, and traffic hitting unready pods if `/health` returns `200` before models are warm in memory. | Bake pinned language models into the container image (or sync from an internal artifact store/PVC in an `initContainer`) and disable runtime model downloads. Gate traffic with a `startupProbe` + model-warm `readinessProbe` (verified via a synthetic translation check) separate from a lightweight `livenessProbe`. |
| **Request Routing & Payload Sizing** | Naive round-robin routing mixes large batch requests with latency-sensitive calls, causing head-of-line blocking in worker threads. Unaligned timeouts/body limits across Ingress and app pods cause inconsistent `413`/`504` errors. | Align `--char-limit` and `--batch-limit` with Ingress body-size and timeout budgets; use least-outstanding-requests routing; scale on `libretranslate_http_requests_in_flight` and CPU; isolate bulk/async translation traffic into a dedicated worker pool. |
| **CPU & Memory Contention** | CTranslate2/ONNX inference is memory- and CPU-bound. Multiple Gunicorn workers duplicating model weights in RAM risk `OOMKilled` (exit 137), while oversubscribed `--threads` under Kubernetes CFS quotas cause severe tail-latency spikes. | Use Guaranteed QoS (`requests == limits`) for memory sized to `workers × model_footprint + headroom`, cap `--threads` to match allocated vCPU limits, and configure a `PodDisruptionBudget` + `preStop` drain sleep for graceful rollouts. |

---

### 2. Testability (Single Application Code Change)

**Recommended change:** Extract an explicit **Translation Engine interface** (e.g., a `TranslationEngine` protocol exposing `list_languages()`, `detect_language()`, and `translate(...)`) and inject it into `create_app(args, translation_engine=None)`, defaulting to the existing Argos/CTranslate2 backend in production.

**Why this change:** Today `create_app()` in `libretranslate/app.py` calls `boot()` and `load_languages()` directly at startup and couples `/translate` tightly to Argos Translate model instances. Introducing a `TranslationEngine` seam lets tests inject a fast, deterministic `FakeTranslationEngine` (and fault-injecting stubs) so CI can validate API schemas, auth, rate limiting, character/batch boundaries, and 500 error handling in milliseconds—without model downloads or brittle assertions on ML text output.

---

### 3. CI/CD (Eliminating the 5-Minute Model Download Delay for PR Builds)

1. **Fast Model-Free PR Gate (Seconds):** Run linting, unit tests, and HTTP contract/auth/rate-limit tests against the injected `FakeTranslationEngine` on every PR commit—zero model downloads required.
2. **Versioned Pre-Baked Model Layer:** Maintain a separate build pipeline triggered only when a pinned model manifest changes (plus scheduled refreshes) that packages the required Argos models into an immutable OCI base image/layer in the internal container registry.
3. **Cached Registry Pull for Live E2E Smoke Checks:** For PRs modifying inference, dependencies, or deployment configs, pull the pre-baked model image from the registry (backed by runner layer caching) and run the black-box suite (`tests/test_translate_contract.py`) against it—turning a 5-minute external download into a fast cached pull + warm-up check.

---

### 4. Production Troubleshooting (Intermittent HTTP 500s While CI Is Green)

First telemetry and logs to inspect, in order:

1. **Ingress / Load Balancer & App Access Logs (by Request/Trace ID):** Filter `status == 500` to isolate whether failures correlate to a specific **pod/replica**, **language pair** (`source`/`target`), **payload size/encoding**, or **tenant**.
2. **Application Stack Traces & Worker Logs:** Inspect the failing pod's Python/Waitress/Gunicorn logs for unhandled exceptions—such as CTranslate2 runtime errors on malformed Unicode/HTML, `sqlite3.OperationalError: database is locked` under concurrent API-key lookups, or `/tmp` disk exhaustion on file/cache writes.
3. **Pod Events, Resource Pressure & Prometheus `/metrics`:** Check `kubectl describe pod` for `OOMKilled` / restarts, CPU CFS throttling metrics, and LibreTranslate's `libretranslate_http_requests_in_flight` and `libretranslate_http_request_duration_seconds` to spot worker saturation or pods serving traffic mid-initialization.
4. **Shared Dependency Health:** Check error rates and latency to Redis (`--req-limit-storage` / `--shared-storage`) and the remote API-key endpoint (`--api-keys-remote`), as transient network timeouts or connection-pool exhaustion in shared state lookups can surface as unhandled 500s.

---

### 5. Execution Proof

Command executed against the running local LibreTranslate instance (http://127.0.0.1:5000):

``powershell
Set-Location "C:\Users\ftritean\source\repos\libretranslate-qe-assessment"
$env:LIBRETRANSLATE_URL = "http://127.0.0.1:5000"
$env:LIBRETRANSLATE_CHAR_LIMIT = "500"
.\.venv\Scripts\pytest.exe -v
``

Saved execution logs:
- Test runner output: [logs/pytest-execution.log](logs/pytest-execution.log)
- LibreTranslate server log: [logs/libretranslate-server.log](logs/libretranslate-server.log)

Terminal output:

``text
============================= test session starts =============================
platform win32 -- Python 3.14.3, pytest-9.1.1, pluggy-1.7.0 -- C:\Users\ftritean\source\repos\libretranslate-qe-assessment\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: C:\Users\ftritean\source\repos\libretranslate-qe-assessment
configfile: pytest.ini
testpaths: tests
collecting ... collected 12 items

tests/test_translate_contract.py::test_health_and_languages_contract PASSED [  8%]
tests/test_translate_contract.py::test_translate_valid_payload_schema PASSED [ 16%]
tests/test_translate_contract.py::test_translate_missing_required_fields_rejected[payload0-q] PASSED [ 25%]
tests/test_translate_contract.py::test_translate_missing_required_fields_rejected[payload1-q] PASSED [ 33%]
tests/test_translate_contract.py::test_translate_missing_required_fields_rejected[payload2-q] PASSED [ 41%]
tests/test_translate_contract.py::test_translate_missing_required_fields_rejected[payload3-source] PASSED [ 50%]
tests/test_translate_contract.py::test_translate_missing_required_fields_rejected[payload4-target] PASSED [ 58%]
tests/test_translate_contract.py::test_translate_non_object_json_rejected PASSED [ 66%]
tests/test_translate_contract.py::test_translate_unsupported_language_or_format_rejected[payload0] PASSED [ 75%]
tests/test_translate_contract.py::test_translate_unsupported_language_or_format_rejected[payload1] PASSED [ 83%]
tests/test_translate_contract.py::test_translate_unsupported_language_or_format_rejected[payload2] PASSED [ 91%]
tests/test_translate_contract.py::test_translate_char_limit_boundary PASSED [100%]

============================== warnings summary ===============================
.venv\Lib\site-packages\requests\__init__.py:109
  C:\Users\ftritean\source\repos\libretranslate-qe-assessment\.venv\Lib\site-packages\requests\__init__.py:109: RequestsDependencyWarning: urllib3 (2.8.0) or chardet (7.7.0)/charset_normalizer (3.5.3) doesn't match a supported version!
    warnings.warn(

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
======================== 12 passed, 1 warning in 1.80s ========================
``
