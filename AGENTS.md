# AGENTS.md — Zero-Friction Instructions for AI Agents

When a user gives you this GitHub repository URL (`USAPI`) and asks you to install/set it up, follow these exact steps:

1. **Clone & Install:**
   - Windows: `git clone https://github.com/jayant104/USAPI.git; cd USAPI; .\setup.ps1`
   - Linux/macOS: `git clone https://github.com/jayant104/USAPI.git && cd USAPI && chmod +x install.sh && ./install.sh`
2. **Start the Backend Server (port 8000):**
   - Windows: `cd backend; .\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000`
   - Linux/macOS: `cd backend && .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000`
3. **Verify Health:**
   - `GET http://localhost:8000/health` returns `{"status":"ok"}`.
4. **Tell the User:**
   - Give them the exact absolute path to the `extension/` folder so they can load it once in `chrome://extensions` (**Developer mode** → **Load unpacked**).
   - The extension auto-connects to `http://localhost:8000/v1/local/bootstrap` in dev mode and provides a **"Copy Prompt & Key for AI Agent"** button.
5. **Operate Any Connected Website Super Fast:**
   - Read `llms.txt` for endpoints.
   - Use `POST http://localhost:8000/mcp` (`tools/list`, `tools/call`) or `GET|POST http://localhost:8000/v1/site/{slug}/{operation}` with `Authorization: Bearer <API_KEY>`.
