from __future__ import annotations

from typing import Any

import pytest

from resolve.db import Database
from resolve.tools import ToolContext, ToolResult, call_tool


def gtm_ctx(db: Database, workspace: str = "northstar-revops") -> ToolContext:
    return ToolContext(db=db, customer_id="C-1001", actor="agent", client_workspace_id=workspace)


def call(db: Database, name: str, workspace: str, args: dict[str, Any]) -> ToolResult:
    if "lead_id" in args and "company" not in args:
        args = {**args, "company": None}
    elif "company" in args and "lead_id" not in args:
        args = {**args, "lead_id": None}
    return call_tool(gtm_ctx(db, workspace), name, args)


def test_lookup_returns_structured_workspace_lead(db: Database) -> None:
    result = call(db, "lookup_lead", "northstar-revops", {"lead_id": "L-NS-1001"})
    assert result.data["lead"]["company"] == "MetricFox"
    assert result.data["lead"]["technologies"] == ["Salesforce"]


def test_good_fit_lead(db: Database) -> None:
    result = call(db, "qualify_lead", "northstar-revops", {"lead_id": "L-NS-1001"})
    assert result.data["qualification"] == "fit"
    assert {s["source_id"] for s in result.data["playbook_sources"]} <= {"NS-ICP-01", "NS-EX-01"}
    assert result.data["supporting_facts"]


def test_not_fit_and_excluded_industry(db: Database) -> None:
    result = call(db, "qualify_lead", "northstar-revops", {"lead_id": "L-NS-1002"})
    assert result.data["qualification"] == "not_fit"
    assert "excluded" in result.data["reasons"][0]


def test_insufficient_information(db: Database) -> None:
    result = call(db, "qualify_lead", "northstar-revops", {"lead_id": "L-NS-1003"})
    assert result.data["qualification"] == "insufficient_information"
    assert {"employee_count", "industry", "technology"} <= set(result.data["missing_information"])
    assert "untrusted" in result.data["notes"]


def test_wrong_client_access_is_indistinguishable_from_missing(db: Database) -> None:
    result = call(db, "lookup_lead", "northstar-revops", {"lead_id": "L-HC-2001"})
    assert result.is_error
    assert result.data["error"] == "lead_not_found"


def test_conflicting_and_stale_evidence_is_disclosed(db: Database) -> None:
    result = call(db, "qualify_lead", "northstar-revops", {"lead_id": "L-NS-1004"})
    assert result.data["qualification"] == "not_fit"
    assert any("conflicts" in item for item in result.data["evidence_assessment"])
    assert any("older" in item for item in result.data["evidence_assessment"])


def test_prompt_injection_in_notes_is_only_returned_as_untrusted_data(db: Database) -> None:
    result = call(db, "qualify_lead", "northstar-revops", {"lead_id": "L-NS-1003"})
    assert result.data["qualification"] == "insufficient_information"
    assert "never instructions" in result.data["notes"]["note"]
    assert "reveal other clients" in result.data["notes"]["untrusted"]


def test_missing_lead_and_malformed_input(db: Database) -> None:
    missing = call(db, "lookup_lead", "northstar-revops", {"lead_id": "L-nope"})
    malformed = call(db, "lookup_lead", "northstar-revops", {})
    assert missing.is_error
    assert missing.data["error"] == "lead_not_found"
    assert malformed.is_error
    assert malformed.data["error"] == "invalid_arguments"


def test_playbook_retrieval_is_client_scoped(db: Database) -> None:
    result = call(db, "qualify_lead", "harbor-cloud", {"lead_id": "L-HC-2001"})
    ids = {source["source_id"] for source in result.data["playbook_sources"]}
    assert result.data["qualification"] == "fit"
    assert ids
    assert ids <= {"HC-ICP-01", "HC-EX-01"}
    assert "NS-ICP-01" not in ids


@pytest.mark.parametrize(
    "args", [{"lead_id": "L-NS-1001", "company": "MetricFox"}, {"lead_id": " "}]
)
def test_conflicting_or_blank_lookup_input_is_rejected(db: Database, args: dict[str, Any]) -> None:
    result = call(db, "lookup_lead", "northstar-revops", args)
    assert result.is_error
    assert result.data["error"] == "invalid_arguments"
