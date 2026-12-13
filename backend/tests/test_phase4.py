"""Phase 4 tests: Extension Discovery Import, Auto-Compiler, OpenAPI, Gateway, and MCP."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.security import ensure_bootstrap_admin_key
from app.engines.http_engine import HttpExecutionResult
from app.main import create_app


@pytest.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_phase4.db"
    monkeypatch.setenv("USAPI_DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")

    from app.core import config
    from app.db import session as db_session
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    config.get_settings.cache_clear()
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    db_session.engine = test_engine
    db_session.AsyncSessionLocal = async_sessionmaker(
        bind=test_engine, class_=AsyncSession, expire_on_commit=False
    )

    await db_session.init_db()
    async with db_session.AsyncSessionLocal() as db:
        admin_key = await ensure_bootstrap_admin_key(db)

    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac, admin_key

    await test_engine.dispose()


@pytest.mark.asyncio
async def test_extension_import_compiles_api_openapi_and_mcp(client):
    ac, admin_key = client
    headers = {"Authorization": f"Bearer {admin_key}"}

    ext_payload = {
        "website": {
            "name": "ShopDemo",
            "base_url": "https://shopdemo.test",
            "domain": "shopdemo.test",
        },
        "session": {
            "label": "chrome-extension",
            "auth_method": "extension_import",
            "cookies": [{"name": "sid", "value": "secret_shop_cookie"}],
            "local_storage": {"cart_id": "c_99"},
        },
        "discovered_apis": [
            {
                "method": "GET",
                "url": "https://shopdemo.test/api/v1/orders",
                "query_params": {"limit": "10"},
                "headers": {"accept": "application/json"},
                "sample_status": 200,
            },
            {
                "method": "POST",
                "url": "https://shopdemo.test/api/v1/cart/add",
                "request_body": {"item_id": "sku_1"},
                "sample_status": 200,
            },
        ],
        "semantic_map": {
            "title": "ShopDemo",
            "element_count": 1,
            "elements": [{"id": "e1", "tag": "button", "role": "button", "name": "Checkout"}],
        },
    }

    res = await ac.post("/v1/discovery/import", json=ext_payload, headers=headers)
    assert res.status_code == 201
    data = res.json()
    assert data["operations_compiled"] == 2
    assert "get_api_v1_orders" in data["operations"]
    assert "post_v1_cart_add" in data["operations"]

    # OpenAPI spec auto-generated
    oa = await ac.get("/v1/site/shopdemo-test/openapi.json")
    assert oa.status_code == 200
    assert "/v1/site/shopdemo-test/get_api_v1_orders" in oa.json()["paths"]

    # Execute compiled REST endpoint
    mocked = HttpExecutionResult(
        status_code=200,
        headers={"content-type": "application/json"},
        body_text='{"orders":[{"id":"ord_1"}]}',
        json_data={"orders": [{"id": "ord_1"}]},
        latency_ms=28,
        classification="ok",
    )
    with patch("app.adapters.executor.http_engine.execute", new=AsyncMock(return_value=mocked)):
        exec_res = await ac.get("/v1/site/shopdemo-test/get_api_v1_orders", headers=headers)
        assert exec_res.status_code == 200
        assert exec_res.json()["data"] == {"orders": [{"id": "ord_1"}]}

        # MCP tools/list + tools/call
        mcp_list = await ac.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers=headers,
        )
        assert mcp_list.status_code == 200
        tool_names = [t["name"] for t in mcp_list.json()["result"]["tools"]]
        assert "usapi__shopdemo-test__get_api_v1_orders" in tool_names

        mcp_call = await ac.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "usapi__shopdemo-test__get_api_v1_orders", "arguments": {}},
            },
            headers=headers,
        )
        assert mcp_call.status_code == 200
        assert mcp_call.json()["result"]["isError"] is False
        assert "ord_1" in mcp_call.json()["result"]["content"][0]["text"]
