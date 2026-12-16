# Contributing to USAPI

Thank you for your interest in contributing to **USAPI (Universal Session-to-API Platform)**!

## Getting Started

1. Fork the repository and clone your fork:
   ```bash
   git clone https://github.com/jayant104/USAPI.git
   cd USAPI/backend
   python -m venv .venv
   # Activate venv and install:
   pip install -e .
   playwright install chromium
   ```
2. Run the backend test suite before making changes:
   ```bash
   pytest -v
   ```
3. If you touch the Chrome Extension (`extension/`), verify `manifest.json` and `background.js` syntax:
   ```bash
   node --check extension/background.js
   ```

## Guidelines

- **Keep changes focused:** Small, well-tested pull requests are preferred.
- **Zero-Bypass Policy:** Do not submit code designed to bypass CAPTCHAs, MFA, OTPs, or anti-bot protections. USAPI uses human-in-the-loop verification flows only.
- **No Secrets:** Never commit API keys (`usapi_live_...`), cookies, `.env` files, or `.db` files.
- **Tests Required:** Add or update pytest tests in `backend/tests/` for any new engine or API behavior.
