# LibreTranslate Enterprise QE Assessment

This repository contains a reproducible local LibreTranslate setup, a decoupled black-box HTTP validation test suite, and an architectural brief for deploying LibreTranslate as an internal multi-tenant translation gateway.

## Phase 1: Environment & Tooling

### Prerequisites
- **OS:** Windows 10/11 (PowerShell 5.1+)
- **Python:** 3.14.3 (or Python 3.10+)
- **Network access on first startup:** Required to download Argos Translate language models (`en` <-> `es`) into the local `.lt_data/` directory.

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
$env:XDG_DATA_HOME  = "$PWD\.lt_data\data"
$env:XDG_CONFIG_HOME = "$PWD\.lt_data\config"
$env:XDG_CACHE_HOME = "$PWD\.lt_data\cache"

.\.venv\Scripts\libretranslate.exe `
  --host 127.0.0.1 `
  --port 5000 `
  --load-only en,es `
  --char-limit 500 `
  --disable-web-ui
```

- **Base URL:** `http://127.0.0.1:5000`
- **Health endpoint:** `GET http://127.0.0.1:5000/health`
- **Model initialization note:** On a cold environment, startup downloads and indexes the `en`/`es` models, and the first `POST /translate` request triggers lazy model loading into memory. Allow up to several minutes on the initial warm-up translation request before running strict latency-sensitive assertions.
