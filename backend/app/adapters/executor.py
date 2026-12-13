"""Executes compiled adapter operations using Tier 1 Fast HTTP Engine."""

from __future__ import annotations

from typing import Any

import yaml

from app.engines.http_engine import HttpExecutionResult, http_engine


def find_operation(yaml_spec: str, operation_name: str) -> dict[str, Any] | None:
    parsed = yaml.safe_load(yaml_spec) or {}
    for op in parsed.get("operations") or []:
        if op.get("name") == operation_name:
            return op
    return None


def list_operations(yaml_spec: str) -> list[dict[str, Any]]:
    parsed = yaml.safe_load(yaml_spec) or {}
    return list(parsed.get("operations") or [])


async def run_adapter_operation(
    op: dict[str, Any],
    secret_bundle: dict[str, Any],
    query_overrides: dict[str, Any] | None = None,
    body_overrides: Any | None = None,
) -> HttpExecutionResult:
    """Execute a compiled adapter operation with decrypted session credentials."""
    merged_params = dict(op.get("default_query") or {})
    if query_overrides:
        merged_params.update(query_overrides)

    json_body = body_overrides if body_overrides is not None else op.get("default_body")

    return await http_engine.execute(
        method=str(op.get("method", "GET")),
        url=str(op["url"]),
        secret_bundle=secret_bundle,
        headers=op.get("headers") or {},
        params=merged_params or None,
        json_body=json_body if str(op.get("method", "GET")).upper() != "GET" else None,
    )
