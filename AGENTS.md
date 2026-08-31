# Agent notes — XENEON Dashboard

## Scope

The active application lives at the repository root. Do not add retired iCUE widget packages, installer binaries, or generated dashboard state.

## Stack

- Python standard-library HTTP server
- Static HTML, CSS, and JavaScript
- No npm, dependency lockfile, bundler, or build step
- Localhost-only by design

## Files

| File | Role |
| --- | --- |
| `server.py` | APIs, hardware reads, SSH polling, and provider feeds |
| `static/index.html` | Tile structure |
| `static/styles.css` | Layout and appearance |
| `static/app.js` | Polling, formatting, and interactions |
| `config.example.json` | Public configuration template |
| `config.json` | Ignored local machine configuration |

## Run and verify

```powershell
& '.\Start XENEON Dashboard.bat'
python -m py_compile .\server.py
node --check .\static\app.js
```

The physical target is 2560×720. Test visual changes at that size.

## Public-repository boundaries

- Never commit `.env`, `config.json`, SSH files, local task data, provider payloads, or agent-session journals.
- Keep the loopback bind guard. The server exposes local process and provider mutations.
- Use environment variables for credentials and account identifiers.
- Keep the app useful when optional hardware or provider credentials are absent.
- Preserve the no-build-step architecture unless a concrete requirement justifies changing it.
