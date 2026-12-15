"""Compiles Extension-captured network APIs & semantic maps into YAML Adapters and OpenAPI specs."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

import yaml


def _make_op_name(method: str, raw_url: str, used: set[str]) -> str:
    parsed = urlparse(raw_url)
    path_parts = [p for p in parsed.path.split("/") if p]
    clean_parts = [re.sub(r"[^a-z0-9]+", "_", p.lower()).strip("_") for p in path_parts[-3:]]
    clean_parts = [p for p in clean_parts if p]
    base = f"{method.lower()}_{'_'.join(clean_parts) or 'root'}"
    candidate = base[:60]
    idx = 2
    while candidate in used:
        candidate = f"{base[:55]}_{idx}"
        idx += 1
    used.add(candidate)
    return candidate


def compile_adapter_yaml(
    website_slug: str,
    base_url: str,
    discovered_apis: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    """Compile discovered XHR/Fetch endpoints into a structured YAML adapter spec."""
    used_names: set[str] = set()
    operations: list[dict[str, Any]] = []

    for item in discovered_apis:
        method = str(item.get("method", "GET")).upper()
        url = str(item.get("url", "")).strip()
        if not url:
            continue
        explicit_name = str(item.get("name", "")).strip()
        if explicit_name and explicit_name not in used_names:
            op_name = explicit_name
            used_names.add(op_name)
        else:
            op_name = _make_op_name(method, url, used_names)
        operations.append(
            {
                "name": op_name,
                "method": method,
                "url": url,
                "headers": item.get("headers") or {},
                "default_query": item.get("query_params") or {},
                "default_body": item.get("request_body"),
                "sample_status": item.get("sample_status"),
            }
        )

    spec_dict = {
        "version": 1,
        "website": website_slug,
        "base_url": base_url,
        "operations": operations,
    }
    return yaml.safe_dump(spec_dict, sort_keys=False), operations


def generate_openapi_spec(website_slug: str, base_url: str, yaml_spec: str) -> dict[str, Any]:
    """Generate an OpenAPI 3.1.0 specification from a compiled YAML adapter."""
    parsed = yaml.safe_load(yaml_spec) or {}
    operations = parsed.get("operations") or []
    paths: dict[str, Any] = {}

    for op in operations:
        op_name = op["name"]
        method = str(op.get("method", "GET")).lower()
        gateway_path = f"/v1/site/{website_slug}/{op_name}"
        http_verb = "get" if method == "GET" else "post"
        paths[gateway_path] = {
            http_verb: {
                "operationId": op_name,
                "summary": f"Proxy {op['method']} {op['url']}",
                "responses": {
                    "200": {
                        "description": "Successful USAPI execution",
                        "content": {"application/json": {"schema": {"type": "object"}}},
                    }
                },
            }
        }

    return {
        "openapi": "3.1.0",
        "info": {
            "title": f"USAPI — {website_slug}",
            "version": "1.0.0",
            "description": f"Auto-compiled API for {base_url}",
        },
        "paths": paths,
    }
