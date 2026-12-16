# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `main` (`0.1.x`) | Yes |

## Security Architecture

USAPI is designed for **authorized, self-hosted** session-to-API workflows:
- **Credential Encryption:** Imported cookies and storage states are encrypted at rest with **AES-256-GCM** using per-website/session AAD (`app/core/vault.py`).
- **API Keys:** Keys (`usapi_live_...`) are SHA-256 hashed in storage, scoped by website allowlist, and rate-limited (`app/core/security.py`, `app/core/ratelimit.py`).
- **SSRF Protection:** All outbound HTTP and Playwright browser requests validate targets against loopback, private IPv4/IPv6, link-local, and cloud metadata ranges (`app/core/ssrf.py`).
- **Cookie Isolation:** HTTP requests filter cookies strictly by domain, path, expiry, and `Secure` flag (`app/engines/http_engine.py`).
- **No Security Bypass:** USAPI never bypasses CAPTCHAs, OTPs, or MFA; it pauses and routes to human-in-the-loop verification (`/verify/{token}`).

## Reporting a Vulnerability

If you discover a security vulnerability, **do not open a public issue** with exploit details or exposed credentials.

Instead, please report it privately to the repository maintainer via GitHub Security Advisories (`Security` tab → `Report a vulnerability` on `jayant104/USAPI`).
