"""MCP exposes the same three GTM registry tools with trusted workspace scope."""

from __future__ import annotations

import json

from mcp import Client

from resolve import audit
from resolve.db import Database
from resolve.mcp_server import build_server


async def test_discovers_only_shared_gtm_tools(db: Database) -> None:
    async with Client(build_server(db, "C-1001")) as client:
        listed = {tool.name: tool for tool in (await client.list_tools()).tools}
    assert set(listed) == {"lookup_lead", "qualify_lead", "create_crm_draft"}
    assert listed["lookup_lead"].annotations.read_only_hint is True  # type: ignore[union-attr]
    assert listed["create_crm_draft"].annotations.read_only_hint is False  # type: ignore[union-attr]


async def test_invocation_uses_guarded_tool_path_and_audit(db: Database) -> None:
    server = build_server(db, "C-1001", "harbor-cloud")
    result = await server.call_tool("qualify_lead", {"lead_id": "L-HC-2001", "company": None})
    payload = json.loads(result.content[0].text)  # type: ignore[union-attr]
    assert payload["qualification"] == "fit"
    assert audit.recent(db, 1)[0]["actor"] == "mcp"
    assert audit.recent(db, 1)[0]["client_workspace_id"] == "harbor-cloud"


async def test_validation_and_client_isolation_over_mcp(db: Database) -> None:
    server = build_server(db, "C-1001", "northstar-revops")
    malformed = await server.call_tool("lookup_lead", {"lead_id": "", "company": None})
    foreign = await server.call_tool("lookup_lead", {"lead_id": "L-HC-2001", "company": None})
    assert malformed.is_error  # type: ignore[union-attr]
    assert json.loads(malformed.content[0].text)["error"] == "invalid_arguments"  # type: ignore[union-attr]
    assert foreign.is_error  # type: ignore[union-attr]
    assert json.loads(foreign.content[0].text)["error"] == "lead_not_found"  # type: ignore[union-attr]


async def test_crm_proposal_over_mcp_is_pending_and_does_not_write(db: Database) -> None:
    server = build_server(db, "C-1001", "northstar-revops")
    result = await server.call_tool(
        "create_crm_draft",
        {
            "operation": "create",
            "lead_id": "L-NS-1003",
            "record_id": None,
            "fields": {
                "company": "Pinecone Studio",
                "contact_name": None,
                "contact_email": None,
                "title": None,
                "industry": None,
                "employee_count": None,
                "location": None,
                "notes": None,
            },
        },
    )
    payload = json.loads(result.content[0].text)  # type: ignore[union-attr]
    assert payload["status"] == "pending_approval"
    assert db.query_one("SELECT id FROM gtm_crm_records WHERE lead_id='L-NS-1003'") is None
    assert audit.recent(db, 1)[0]["actor"] == "mcp"
