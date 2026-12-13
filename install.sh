#!/usr/bin/env bash
set -e

echo "=== USAPI One-Command Installer ==="
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[dev]"
playwright install chromium

echo ""
echo "USAPI installed! Start the server with:"
echo "  cd backend && source .venv/bin/activate && uvicorn app.main:app --host 0.0.0.0 --port 8000"
echo "Bootstrap Admin Key will be written to backend/data/.admin.key on first boot."
