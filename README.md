# USAPI — Universal Session-to-API Platform

**Give this GitHub repo link to any AI Agent → Install in 1 step → Capture any website with the Chrome Extension → Run super-fast APIs.**

---

## 3 Simple Steps to Use USAPI

### Step 1: Give this Repo to Your AI Agent
Paste this repo URL (`https://github.com/jayant104/USAPI`) into any AI Agent (Antigravity, Claude, Cursor, etc.) and say:
> *"Clone, install, and start USAPI from this repo, then tell me the `extension/` folder path."*

*(Or run `.\setup.ps1` on Windows / `./install.sh` on Linux/macOS / `docker compose up --build`.)*

### Step 2: Download & Load the Chrome Extension (Once)
* **Direct 1-Click Download:** [Download `usapi-extension.zip`](https://github.com/jayant104/USAPI/raw/main/dist/usapi-extension.zip) → Unzip it.
1. Open `chrome://extensions` in Chrome or Edge.
2. Turn **Developer mode** ON.
3. Click **Load unpacked** → select the unzipped folder (or `extension/` if you cloned the repo).
4. The extension **auto-connects** to your local USAPI server (`http://localhost:8000`) with zero manual key setup!

*(Optional Cloudflare Edge Mirror: Deploy `cloudflare/` in 1 command with `cd cloudflare && npx wrangler deploy` to host a fast global Cloudflare Workers download page at `/download/usapi-extension.zip`.)*

### Step 3: Capture Any Website & Give to AI Agent
1. Open any website where you are logged in.
2. Click the **USAPI** extension icon → **1. Start Recording APIs**.
3. Click/browse normally for a few seconds → click **2. Generate API (1-Click)**.
4. Click **3. Copy Prompt & Key for AI Agent** and paste it into your AI Agent — your AI agent now interacts with that website at **HTTP speed (~50-400ms)** via REST or MCP!

---

## AI Agent Integration
- **MCP Endpoint:** `POST http://localhost:8000/mcp`
- **Per-Site OpenAPI Spec:** `GET http://localhost:8000/v1/site/{slug}/openapi.json`
- **Live Verification Center (CAPTCHA/OTP):** `GET http://localhost:8000/verify/{token}`
- **Control Panel Dashboard:** `http://localhost:3000` (`cd frontend && npm install && npm run dev`)
