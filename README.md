# USAPI — Universal Session-to-API Platform

**One Gateway. Any Website. Fast AI-Ready APIs.**

USAPI turns authorized browser sessions and captured network traffic into fast, structured REST APIs and MCP tools for AI agents and automations — complete with AES-256-GCM encrypted session storage, a Chrome Extension auto-recorder, and a live CDP Human Verification Center.

## Quick Start

### Option 1: One-Command Local Setup
- **Windows (PowerShell):** `.\setup.ps1`
- **Linux / macOS:** `chmod +x install.sh && ./install.sh`

Start the backend:
```bash
cd backend
uvicorn app.main:app --host 0.0.0.0 --port 8000
```
On first boot, an initial Admin API Key is generated in `backend/data/.admin.key`.

### Option 2: Docker Compose (Backend + Frontend + Postgres + Redis)
```bash
docker compose up --build
```
- Backend API & Swagger Docs: `http://localhost:8000/docs`
- Control Panel Dashboard: `http://localhost:3000`

### Option 3: Load Chrome Extension (Auto-API Recorder)
1. Open `chrome://extensions` in Chrome or Edge.
2. Enable **Developer mode**.
3. Click **Load unpacked** and select the `extension/` folder.
4. Visit any website, click **Start Recording APIs**, browse normally, then click **Generate USAPI (1-Click)**.

## AI Agent Integration (MCP & OpenAPI)
- **MCP Endpoint:** `POST http://localhost:8000/mcp` (JSON-RPC 2.0 `initialize`, `tools/list`, `tools/call`)
- **Per-Site OpenAPI Spec:** `GET http://localhost:8000/v1/site/{slug}/openapi.json`
- **Live Verification Center:** `GET http://localhost:8000/verify/{token}`

## Repository Structure
- `backend/` — FastAPI gateway, AES-256-GCM vault, `curl_cffi` HTTP engine, Playwright pool, CDP verification, MCP server
- `extension/` — Chrome/Edge Manifest V3 extension (Session + Network API + Semantic DOM Map recorder)
- `frontend/` — Next.js Control Panel Dashboard
