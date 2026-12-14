"""Human-in-the-loop: operators approve or reject tool calls that were parked by policy."""

from __future__ import annotations

import json
from typing import Any

from resolve import audit
from resolve.db import Database, dumps, utcnow
from resolve.tools import ToolContext, call_tool
from resolve.tools.base import ToolError


class ApprovalError(Exception):
    pass


def list_approvals(db: Database, status: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM approvals"
    rows = (
        db.query(f"{sql} WHERE status = ? ORDER BY created_at", (status,))
        if status
        else db.query(f"{sql} ORDER BY created_at DESC")
    )
    return [_decode(row) for row in rows]


def get_approval(db: Database, approval_id: str) -> dict[str, Any] | None:
    row = db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
    return _decode(row) if row else None


def decide(
    db: Database, approval_id: str, *, approve: bool, operator: str, note: str | None = None
) -> dict[str, Any]:
    """Record the decision. Approval re-runs the original call, so policy is checked again."""
    approval = get_approval(db, approval_id)
    if approval is None:
        raise ApprovalError(f"Unknown approval {approval_id}")
    if approval["tool_name"] == "create_crm_draft":
        return _decide_crm(db, approval_id, approve=approve, operator=operator, note=note)
    status = "approved" if approve else "rejected"
    # Claim the row first so two operators can never execute the same action twice.
    with db.connect() as conn:
        claimed = conn.execute(
            "UPDATE approvals SET status = ?, decided_by = ?, note = ?, decided_at = ? "
            "WHERE id = ? AND status = 'pending'",
            (status, operator, note, utcnow().isoformat(), approval_id),
        ).rowcount
    if not claimed:
        raise ApprovalError(f"Approval {approval_id} is already {approval['status']}")

    if approve:
        ctx = ToolContext(
            db=db,
            customer_id=approval["customer_id"],
            actor="operator",
            client_workspace_id=approval.get("client_workspace_id") or "northstar-revops",
            conversation_id=approval["conversation_id"],
            approved_by=operator,
        )
        executed = call_tool(ctx, approval["tool_name"], approval["arguments"])
        result = {"is_error": executed.is_error, "data": executed.data}
    else:
        rejection = {"status": "rejected_by_specialist", "note": note or "No reason given."}
        result = {"is_error": False, "data": rejection}
    with db.connect() as conn:
        conn.execute("UPDATE approvals SET result = ? WHERE id = ?", (dumps(result), approval_id))
    audit.record(
        db,
        actor="operator",
        tool="approval_decision",
        arguments={"approval_id": approval_id, "decision": status, "note": note},
        outcome=status,
        detail=result,
        customer_id=approval["customer_id"],
        conversation_id=approval["conversation_id"],
    )
    return {**approval, "status": status, "result": result, "decided_by": operator, "note": note}


def _decide_crm(
    db: Database, approval_id: str, *, approve: bool, operator: str, note: str | None
) -> dict[str, Any]:
    """Serialize CRM decisions and atomically commit approval, CRM mutation, and audit rows."""
    from resolve.tools.handlers import commit_crm_proposal

    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        if row is None:
            raise ApprovalError(f"Unknown approval {approval_id}")
        approval = dict(row)
        if approval["status"] != "pending" and approval["result"]:
            stored_result = json.loads(approval["result"])
            attempted = "approved" if approve else "rejected"
            _audit_row(
                conn,
                actor="operator",
                customer_id=approval["customer_id"],
                conversation_id=approval["conversation_id"],
                tool="approval_decision",
                arguments={"approval_id": approval_id, "decision_attempt": attempted},
                outcome=f"already_{approval['status']}",
                detail=stored_result["data"],
                client_workspace_id=approval["client_workspace_id"],
            )
            return _decode(approval)
        if approval["status"] != "pending":
            raise ApprovalError(f"Approval {approval_id} is already {approval['status']}")
        status = "approved" if approve else "rejected"
        args = json.loads(approval["arguments"])
        outcome = status
        if approve:
            try:
                data = commit_crm_proposal(conn, approval["client_workspace_id"], args)
                result: dict[str, Any] = {"is_error": False, "data": data}
                outcome = "committed"
            except ToolError as exc:
                result = {"is_error": True, "data": {"error": exc.code, "message": str(exc)}}
                outcome = exc.code
        else:
            result = {
                "is_error": False,
                "data": {"status": "rejected", "note": note or "No reason given."},
            }
        decided_at = utcnow().isoformat()
        conn.execute(
            "UPDATE approvals SET status=?, decided_by=?, note=?, decided_at=?, result=? "
            "WHERE id=? AND status='pending'",
            (status, operator, note, decided_at, dumps(result), approval_id),
        )
        _audit_row(
            conn,
            actor="operator",
            customer_id=approval["customer_id"],
            conversation_id=approval["conversation_id"],
            tool="create_crm_draft",
            arguments={"approval_id": approval_id, "decision": status},
            outcome=outcome,
            detail=result["data"],
            client_workspace_id=approval["client_workspace_id"],
        )
        _audit_row(
            conn,
            actor="operator",
            customer_id=approval["customer_id"],
            conversation_id=approval["conversation_id"],
            tool="approval_decision",
            arguments={"approval_id": approval_id, "decision": status, "note": note},
            outcome=status,
            detail=result["data"],
            client_workspace_id=approval["client_workspace_id"],
        )
        approval.update(
            status=status,
            decided_by=operator,
            note=note,
            decided_at=decided_at,
            result=dumps(result),
        )
    return _decode(approval)


def _audit_row(
    conn: Any,
    *,
    actor: str,
    customer_id: str,
    conversation_id: str | None,
    tool: str,
    arguments: dict[str, Any],
    outcome: str,
    detail: dict[str, Any],
    client_workspace_id: str | None,
) -> None:
    conn.execute(
        "INSERT INTO audit_log (ts, actor, customer_id, conversation_id, tool, arguments, "
        "outcome, detail, client_workspace_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            utcnow().isoformat(),
            actor,
            customer_id,
            conversation_id,
            tool,
            dumps(arguments),
            outcome,
            dumps(detail),
            client_workspace_id,
        ),
    )


def _decode(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "arguments": json.loads(row["arguments"]),
        "result": json.loads(row["result"]) if row["result"] else None,
    }
