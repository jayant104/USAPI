"""Built-in MCP (Model Context Protocol) JSON-RPC 2.0 endpoint for AI Agents."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.executor import find_operation, list_operations, run_adapter_operation
from app.api.routes_web import UniversalWebRequest, execute_universal_web
from app.core.security import check_website_permission, require_api_key
from app.core.vault import get_vault
from app.db.models import AdapterSpec, ApiKey, EncryptedCredential, SessionRecord, Website
from app.db.session import get_db

router = APIRouter(tags=["mcp"])


class McpRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: int | str | None = None
    method: str
    params: dict[str, Any] = {}


def _ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


@router.post("/mcp")
async def mcp_endpoint(
    payload: McpRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
    if payload.method == "initialize":
        return _ok(
            payload.id,
            {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "usapi-mcp", "version": "0.1.0"},
                "capabilities": {"tools": {}},
            },
        )

    if payload.method == "tools/list":
        rows = (
            await db.execute(
                select(Website, AdapterSpec).join(AdapterSpec, AdapterSpec.website_id == Website.id)
            )
        ).all()
        tools: list[dict[str, Any]] = [
            {
                "name": "usapi_web",
                "description": "Universal Web API: extract (title/phones/emails/links/text), research_batch (parallel URLs), interact (click/fill), upload (returns clean result links), download, or api.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["extract", "research_batch", "interact", "upload", "download", "api", "auto"]},
                        "website": {"type": "string"},
                        "goal": {"type": "string"},
                        "url": {"type": "string"},
                        "urls": {"type": "array", "items": {"type": "string"}},
                        "fields": {"type": "array", "items": {"type": "string"}},
                        "steps": {"type": "array", "items": {"type": "object"}},
                        "pre_steps": {"type": "array", "items": {"type": "object"}},
                        "file_path": {"type": "string"},
                        "file_chooser_trigger": {"type": "string"},
                        "target": {"type": "string"},
                        "operation": {"type": "string"},
                        "query": {"type": "object"},
                        "body": {"type": "object"},
                    },
                    "required": ["action"],
                },
            }
        ]
        for website, adapter in rows:
            for op in list_operations(adapter.yaml_spec):
                tools.append(
                    {
                        "name": f"usapi__{website.slug}__{op['name']}",
                        "description": f"[{website.domain}] {op['method']} {op['url']}",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "query": {"type": "object", "description": "Optional query params"},
                                "body": {"type": "object", "description": "Optional JSON request body"},
                            },
                        },
                    }
                )
        return _ok(payload.id, {"tools": tools})

    if payload.method == "tools/call":
        tool_name = str(payload.params.get("name", ""))
        arguments = payload.params.get("arguments") or {}
        if tool_name == "usapi_web":
            req = UniversalWebRequest(**arguments)
            result = await execute_universal_web(req, db, api_key)
            return _ok(
                payload.id,
                {
                    "content": [{"type": "text", "text": json.dumps(result)}],
                    "isError": not result.get("success", False),
                },
            )
        parts = tool_name.split("__", 2)
        if len(parts) != 3 or parts[0] != "usapi":
            return _err(payload.id, -32602, f"Invalid tool name '{tool_name}'.")

        _, slug, op_name = parts
        check_website_permission(api_key, slug)

        row = (
            await db.execute(
                select(Website, AdapterSpec)
                .join(AdapterSpec, AdapterSpec.website_id == Website.id)
                .where(Website.slug == slug)
            )
        ).first()
        if not row:
            return _err(payload.id, -32602, f"Website '{slug}' not found.")
        website, adapter = row

        op = find_operation(adapter.yaml_spec, op_name)
        if not op:
            return _err(payload.id, -32602, f"Operation '{op_name}' not found.")

        ses_row = (
            await db.execute(
                select(SessionRecord, EncryptedCredential)
                .join(EncryptedCredential, EncryptedCredential.session_id == SessionRecord.id)
                .where(SessionRecord.website_id == website.id, SessionRecord.status == "active")
                .order_by(SessionRecord.created_at.desc())
            )
        ).first()
        if not ses_row:
            return _err(payload.id, -32000, f"No active session for '{slug}'.")
        session_record, cred = ses_row
        bundle = get_vault().decrypt_json(
            cred.nonce, cred.ciphertext, aad=f"{website.id}:{session_record.id}"
        )

        result = await run_adapter_operation(
            op=op,
            secret_bundle=bundle,
            query_overrides=arguments.get("query"),
            body_overrides=arguments.get("body"),
        )
        content_data = result.json_data if result.json_data is not None else result.body_text[:4000]
        return _ok(
            payload.id,
            {
                "content": [{"type": "text", "text": json.dumps(content_data)}],
                "isError": result.classification != "ok",
            },
        )

    return _err(payload.id, -32601, f"Method '{payload.method}' not supported.")
