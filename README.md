# USAPI — Universal Session-to-API Platform

**Turn any logged-in website into a fast REST API & MCP server for your AI Agent in 1 click — with live human-in-the-loop popups whenever CAPTCHA, OTP, 2FA, or Login appears.**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue.svg)](#installation--setup)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688.svg)](#api--mcp-quick-reference)
[![MCP Ready](https://img.shields.io/badge/MCP-JSON--RPC%202.0-purple.svg)](#api--mcp-quick-reference)
[![Chrome Extension](https://img.shields.io/badge/Extension-Manifest%20V3-orange.svg)](#step-2-install-the-chrome-extension-once)

---

## Why USAPI?

Most AI browser agents launch a heavy browser and take screenshots on **every** request — making them slow (`10–30s` per call), expensive on LLM vision tokens, and quick to hit `"This browser is not secure"` or CAPTCHA walls.

**USAPI solves this with a 2-tier engine + 1-click Chrome Extension:**
- **Fast HTTP First (`~0.3–1.3s`):** Uses your captured session cookies and `curl_cffi` (with Chrome TLS impersonation & connection pooling) to run read/extract/API requests without opening a browser.
- **Real Chrome Only When Needed:** Uses your installed Google Chrome (`channel="chrome"`) with per-session persistent profiles for JS-heavy actions, uploads, and multi-step workflows.
- **Zero-Bypass Human Verification:** Never tries to break CAPTCHA/OTP/2FA. Instead, it immediately pauses the live browser, rings a gentle local alert chime (no browser permissions needed), pops open a **clickable live window** on your screen, and resumes the exact workflow the moment you click **Done**.

---

## What Can You Do With USAPI?

- **Turn Any Site Into an API:** Capture your logged-in session and background XHR/Fetch calls in 1 click → get a ready **API Key**, **OpenAPI spec**, and **MCP endpoint**.
- **Fast Bulk Research & Extraction:** Extract titles, phones, emails, links, and page text across single pages or parallel URL batches (`extract`, `research_batch`).
- **Upload Files & Get Clean Links:** Attach local files/images/videos, submit forms, and return only clean generated result links (`upload`).
- **Automate Multi-Step Workflows:** Run click, fill, scroll, and extract sequences (`interact`), and cache working flows as reusable `SiteSkill`s (`auto`).
- **Handle Logins, OTPs, & CAPTCHAs Smoothly:** Complete human checks in a floating popup window and let USAPI save the verified session and continue right where it left off.

---

## Installation & Setup

You only need **one local server (`http://localhost:8000`)** and the **Chrome Extension** — no separate frontend dashboard required.

### Option A: Let Your AI Agent Install It (Fastest)
Paste this repo link into any AI Agent (Antigravity, Claude, Cursor, Windsurf, etc.) and say:
> *"Clone `https://github.com/jayant104/USAPI`, install dependencies, start USAPI on `http://localhost:8000`, and give me the `extension/` folder path."*

### Option B: Manual Setup

#### 1. Clone & Start the Backend Server

**Windows (PowerShell):**
```powershell
git clone https://github.com/jayant104/USAPI.git
cd USAPI
.\setup.ps1
```
Or run manually without the script:
```powershell
git clone https://github.com/jayant104/USAPI.git
cd USAPI\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
playwright install chromium
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

**macOS / Linux:**
```bash
git clone https://github.com/jayant104/USAPI.git
cd USAPI
chmod +x install.sh && ./install.sh
```
Or run manually:
```bash
git clone https://github.com/jayant104/USAPI.git
cd USAPI/backend
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
playwright install chromium
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

**Docker:**
```bash
git clone https://github.com/jayant104/USAPI.git
cd USAPI
docker compose up --build
```

Verify the server is running:
```bash
curl http://localhost:8000/health
# {"status":"ok","service":"usapi","version":"0.1.0"}
```

#### 2. Install the Chrome Extension (Once)
* **Direct Download:** [Download `usapi-extension.zip`](https://github.com/jayant104/USAPI/raw/main/dist/usapi-extension.zip) and unzip it *(or use the `extension/` folder inside your cloned repo)*.
1. Open **`chrome://extensions`** in Chrome or Edge.
2. Enable **Developer mode** (top-right toggle).
3. Click **Load unpacked** and select the unzipped folder (or `USAPI/extension`).
4. Done — the extension auto-connects to `http://localhost:8000` and listens for live verification popups.

*(Optional Cloudflare Mirror: Deploy `cloudflare/` in 1 command via `cd cloudflare && npx wrangler deploy` to host your own extension download page.)*

---

## 3-Step Daily Workflow

```text
1. Open any logged-in website in Chrome
        │
        ▼
2. Click USAPI Extension ─► "1. Start Recording APIs" ─► Browse/Click ─► "2. Generate API (1-Click)"
        │
        ▼
3. Click "3. Copy Prompt & Key for AI Agent" ─► Paste into your AI Agent ─► Done!
```

When your AI Agent hits a **CAPTCHA, OTP, 2FA, `"Verify it's you"`, or Login screen**:
1. USAPI pauses the live browser tab and triggers a **floating Chrome popup window** + **gentle local alert chime**.
2. Your first click/keypress silences the chime immediately.
3. Complete the verification right inside the clickable popup (mouse, scroll, keyboard, or quick-paste box) and click **`Done — Save & Continue Backend`**.
4. USAPI saves the updated session & persistent Chrome profile and automatically resumes the paused `interact` / `upload` flow.

---

## Complete Feature List

### Execution & Speed
- **Tier 1 Fast HTTP Engine:** `curl_cffi` async client with Chrome TLS impersonation, **per-loop connection pooling** (zero cross-request cookie leakage), and RFC 6265 cookie isolation.
- **Tier 2 Real Chrome Engine:** Launches installed Google Chrome (`channel="chrome"`, clean user-agent, `navigator.webdriver` masked) with graceful fallback to bundled Chromium.
- **Per-Session Persistent Chrome Profiles:** Stores isolated browser profiles under `data/profiles/<session_id>/` so trusted devices stay verified across runs without locking your personal Chrome.
- **Screenshot-Free Semantic Maps:** Extracts compact interactive DOM elements, active dialogs, and iframe signals without expensive VLM screenshot loops.
- **SiteSkill Memory (`auto`):** Caches successful step sequences per website and routes future goals through cached skills → compiled XHR APIs → semantic inspection.

### Chrome Extension & Auto-Discovery
- **1-Click Capture:** Packages cookies, `localStorage`, `sessionStorage`, semantic DOM map, and background XHR/Fetch calls into a single import payload.
- **XHR-to-OpenAPI & MCP Compiler:** Automatically generates `/v1/site/{slug}/openapi.json`, `/v1/site/{slug}/{operation}`, and MCP tools.
- **Floating Verification Auto-Popup:** Manifest V3 service worker listens on `/v1/verifications/events` (`chrome.alarms` keepalive + `/health` offline guard) and opens a single clean `chrome.windows` popup with zero page reloads.

### 3-Layer Universal Challenge Analyzer
- **Layer 1 (Network & WAF):** Detects `401/403/429/503`, `cf-mitigated`, `x-datadome`, `x-px-block`, `x-amzn-waf-action`, and challenge JSON payloads.
- **Layer 2 (Multi-Frame DOM):** Scans main document **and all nested `<iframe>`s** for Cloudflare Turnstile, DataDome, Arkose/FunCaptcha, GeeTest, PerimeterX, Amazon WAF, reCAPTCHA, hCaptcha, YouTube auth dialogs, OTP/2FA inputs, and login walls.
- **Layer 3 (HTTP Soft-Block Classifier):** Catches `200 OK` challenge/login pages so they never silently pass as normal content.
- **Auto Popup-Tab Switch:** Live `/verify/{token}` stream automatically switches to newly opened OAuth/2FA popup tabs (`context.on("page")`) and switches back when closed.
- **Mid-Flow Auto-Resume:** Clicking **Done** saves credentials and automatically resumes remaining `interact` steps or `upload` completion on the same live page.

### Security & Safety
- **AES-256-GCM Encrypted Vault:** All imported cookies/tokens are encrypted at rest with per-website/session AAD.
- **Scoped API Keys & Rate Limits:** SHA-256 hashed keys (`usapi_live_...`), per-website allowlists, and sliding-window RPM limits.
- **SSRF & Redirect Protection:** Blocks loopback, private IPv4/IPv6, link-local, and cloud metadata endpoints across both HTTP redirects and Playwright browser requests.

---

## USAPI vs. Alternatives

| Feature / Capability | **USAPI** | **Browser Use** | **Firecrawl** | **Stagehand** | **Skyvern** | **Playwright MCP** |
|---|---|---|---|---|---|---|
| **1-Click Chrome Extension Session Capture** | **Yes** | No | No | No | No | No |
| **Compiles Recorded XHRs → REST + OpenAPI** | **Yes** | No | No | No | No | No |
| **Fast HTTP Replay (`curl_cffi` + Pooling)** | **Yes (~0.3–1.3s)** | No (Browser only) | Scrape API only | No (Browser only) | No (Browser only) | No (Browser only) |
| **Real Chrome Fallback + Persistent Profiles** | **Yes** | Manual config | Cloud-managed | Manual config | Cloud/Docker | Chromium only |
| **Zero-VLM Semantic DOM Inspection** | **Yes** | Uses LLM + Vision | Markdown/JSON | Uses LLM | Uses Vision + LLM | Accessibility tree |
| **3-Layer Analyzer (Network + Nested Iframes)** | **Yes** | Basic | Anti-bot proxy | Manual | Visual detection | Manual |
| **Live Floating Popup + Alarm + `Done` Resume** | **Yes (Built-in)** | Manual | No | No | Portal UI | Manual |
| **MCP Server (`usapi_web` + Per-Site Tools)** | **Yes** | Community/Custom | Yes | No | No | Yes |
| **Self-Hosted Encrypted Session Vault** | **Yes (AES-256-GCM)** | No | Cloud | No | Yes | No |

### Extra Things Only USAPI Combines in One Package
1. **Browser-to-API Conversion:** Turns your real browser session into fast HTTP endpoints without writing scrapers from scratch.
2. **True Hybrid Routing:** Runs fast HTTP whenever possible and escalates to real Chrome only when JS/upload requires it.
3. **Zero-Reload Extension Auto-Popup + Alarm:** Alerts you instantly when human action is required, lets you solve OTP/CAPTCHA/login in a single floating window, and resumes the exact paused page on **Done**.

---

## API & MCP Quick Reference

* **Base URL:** `http://localhost:8000`
* **Auth Header:** `Authorization: Bearer usapi_live_...` (or `X-API-Key: usapi_live_...`)
* **Universal Endpoint (`POST /v1/web`):**
  * `extract` — Fast HTTP HTML/contact/link extraction
  * `research_batch` — Parallel multi-URL extraction
  * `interact` — Multi-step browser automation (`goto`, `fill`, `click`, `press`, `scroll`, `wait`, `extract`)
  * `upload` — File/video upload with clean result link extraction & `Done` auto-resume
  * `download` — Authenticated file download
  * `api` — Execute compiled per-site XHR operation
  * `auto` — Smart router (`SiteSkill` → compiled XHR → semantic inspection)
* **MCP Server:** `POST http://localhost:8000/mcp` (`usapi_web` + per-site tools)
* **Per-Site OpenAPI Spec:** `GET http://localhost:8000/v1/site/{slug}/openapi.json`
* **Live Verification UI:** `GET http://localhost:8000/verify/{token}`

See [`llms.txt`](llms.txt) for a compact AI-agent reference.

---

## Safe Usage Guidelines (Sweet Spot)

To avoid anti-bot rate limits or account warnings on strict platforms (Google/YouTube, Facebook, Amazon, LinkedIn):

| Action Type | Recommended Sweet Spot | Notes |
|---|---|---|
| **Read / Extract (`extract`, `api`, `research_batch`)** | **5–15 requests/min** (max 3–5 parallel per domain) | Runs via Tier 1 HTTP without browser overhead |
| **Write / Post / Upload (`upload`, `interact`)** | **1 action every 3–5 min** (5–8 per batch, 10–15/day) | Run sequentially (1 at a time) and reuse the same persistent `session_id` |
| **When Verification Appears** | Complete it manually in the popup | Never run rapid retry loops on failed logins/2FA; use official APIs for 20–50+ daily bulk posts |
