# AGENTS.md — Instructions for AI Agents

This repository (`USAPI`) is designed to be installed, run, and operated easily by AI agents.

## Setup
1. Create a Python virtual environment in `backend/` and install with `pip install -e ".[dev]"`.
2. Start the server: `uvicorn app.main:app --host 0.0.0.0 --port 8000`.
3. Check health: `GET http://localhost:8000/health`.
4. Read `llms.txt` for endpoint summaries and authentication headers.

## Security Rules
- Never log raw cookies, tokens, or `USAPI_MASTER_KEY`.
- All API calls (except `/health` and `/docs`) require `Authorization: Bearer <USAPI_API_KEY>`.
