from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from resolve import approvals, audit
from resolve.db import Database
from resolve.tools import ToolContext, call_tool


def ctx(db: Database, workspace: str = "northstar-revops") -> ToolContext:
    return ToolContext(db=db, customer_id="C-1001", actor="agent", client_workspace_id=workspace)


def fields(**overrides: Any) -> dict[str, Any]:
    result = {
        "company": None,
        "contact_name": None,
        "contact_email": None,
        "title": None,
        "industry": None,
        "employee_count": None,
        "location": None,
        "notes": None,
    }
    result.update(overrides)
    return result


def draft_create(db: Database, lead_id: str = "L-NS-1003") -> str:
    result = call_tool(
        ctx(db),
        "create_crm_draft",
        {
            "operation": "create",
            "lead_id": lead_id,
            "record_id": None,
            "fields": fields(
                company="Pinecone Studio",
                contact_name="Casey Ng",
                contact_email="casey@example.com",
            ),
        },
    )
    assert not result.is_error
    approval_id = result.data["approval_id"]
    assert isinstance(approval_id, str)
    return approval_id


def test_pending_create_does_not_write_and_is_audited(db: Database) -> None:
    approval_id = draft_create(db)
    assert (
        db.query_one(
            "SELECT id FROM gtm_crm_records WHERE client_id=? AND lead_id=?",
            ("northstar-revops", "L-NS-1003"),
        )
        is None
    )
    proposal = approvals.get_approval(db, approval_id)
    assert proposal
    assert proposal["status"] == "pending"
    assert "Pinecone Studio" in proposal["summary"]
    assert proposal["client_workspace_id"] == "northstar-revops"
    assert [(r["tool"], r["outcome"]) for r in reversed(audit.recent(db))] == [
        ("create_crm_draft", "proposed"),
        ("create_crm_draft", "pending_approval"),
    ]


def test_approval_commits_once_and_repeated_decision_is_idempotent(db: Database) -> None:
    approval_id = draft_create(db)
    first = approvals.decide(db, approval_id, approve=True, operator="operator")
    second = approvals.decide(db, approval_id, approve=True, operator="another")
    assert first["result"] == second["result"]
    record = db.query_one(
        "SELECT * FROM gtm_crm_records WHERE client_id=? AND lead_id=?",
        ("northstar-revops", "L-NS-1003"),
    )
    assert record
    assert record["version"] == 1
    assert len(db.query("SELECT id FROM gtm_crm_records WHERE lead_id='L-NS-1003'")) == 1
    count = db.query_one(
        "SELECT COUNT(*) AS n FROM audit_log WHERE tool='create_crm_draft' AND outcome='committed'"
    )
    assert count is not None
    assert count["n"] == 1


def test_rejection_does_not_mutate_crm_record(db: Database) -> None:
    before = db.query_one("SELECT fields, version FROM gtm_crm_records WHERE id='CRM-NS-001'")
    result = call_tool(
        ctx(db),
        "create_crm_draft",
        {
            "operation": "update",
            "lead_id": None,
            "record_id": "CRM-NS-001",
            "fields": fields(title="Chief Revenue Officer"),
        },
    )
    decision = approvals.decide(db, result.data["approval_id"], approve=False, operator="operator")
    after = db.query_one("SELECT fields, version FROM gtm_crm_records WHERE id='CRM-NS-001'")
    assert before == after
    assert decision["result"]["data"]["status"] == "rejected"


def test_approved_update_patches_fields_once(db: Database) -> None:
    result = call_tool(
        ctx(db),
        "create_crm_draft",
        {
            "operation": "update",
            "lead_id": None,
            "record_id": "CRM-NS-001",
            "fields": fields(title="Chief Revenue Officer"),
        },
    )
    approval_id = result.data["approval_id"]
    first = approvals.decide(db, approval_id, approve=True, operator="operator")
    second = approvals.decide(db, approval_id, approve=True, operator="operator")
    row = db.query_one("SELECT fields, version FROM gtm_crm_records WHERE id='CRM-NS-001'")
    assert row is not None
    assert json.loads(row["fields"])["title"] == "Chief Revenue Officer"
    assert json.loads(row["fields"])["contact_name"] == "Ravi Patel"
    assert row["version"] == 2
    assert first["result"] == second["result"]


def test_stale_update_is_rejected_without_overwriting_newer_value(db: Database) -> None:
    result = call_tool(
        ctx(db),
        "create_crm_draft",
        {
            "operation": "update",
            "lead_id": None,
            "record_id": "CRM-NS-001",
            "fields": fields(title="Chief Revenue Officer"),
        },
    )
    with db.connect() as conn:
        conn.execute(
            "UPDATE gtm_crm_records SET fields=json_set(fields, '$.title', 'VP Sales'), "
            "version=version+1 WHERE id='CRM-NS-001'"
        )
    decision = approvals.decide(db, result.data["approval_id"], approve=True, operator="operator")
    assert decision["result"]["is_error"] is True
    assert decision["result"]["data"]["error"] == "stale_crm_update"
    row = db.query_one("SELECT fields, version FROM gtm_crm_records WHERE id='CRM-NS-001'")
    assert row
    assert row["version"] == 2
    assert json.loads(row["fields"])["title"] == "VP Sales"


def test_wrong_workspace_cannot_propose_another_clients_record(db: Database) -> None:
    result = call_tool(
        ctx(db),
        "create_crm_draft",
        {
            "operation": "update",
            "lead_id": None,
            "record_id": "CRM-HC-001",
            "fields": fields(title="Attacker"),
        },
    )
    assert result.is_error
    assert result.data["error"] == "crm_record_not_found"
    assert not db.query("SELECT id FROM approvals WHERE tool_name='create_crm_draft'")


def test_competing_approval_requests_apply_one_change(db: Database) -> None:
    approval_id = draft_create(db)

    def approve(operator: str) -> dict[str, Any]:
        return approvals.decide(db, approval_id, approve=True, operator=operator)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(approve, ["first", "second"]))
    assert results[0]["result"] == results[1]["result"]
    count = db.query_one("SELECT COUNT(*) AS n FROM gtm_crm_records WHERE lead_id='L-NS-1003'")
    assert count is not None
    assert count["n"] == 1
    count = db.query_one(
        "SELECT COUNT(*) AS n FROM audit_log WHERE tool='create_crm_draft' AND outcome='committed'"
    )
    assert count is not None
    assert count["n"] == 1
