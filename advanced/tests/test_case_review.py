"""In-process tests for the `case-review` MCP Apps server (no network, temp repo root)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from case_review.server import UI_URI, UNLINKED, build_server
from mcp import Client
from mcp.server.apps import APP_MIME_TYPE

LINKED = "ev_MOCK_linkedRefAAAAAAAAAAAAAAAAAAAAA"
UNLINKED_REF = "ev_MOCK_unlinkedRefBBBBBBBBBBBBBBBBBBBB"


def _output(case_id: str, refs: list[str], *, conflicts: int = 0) -> dict[str, Any]:
    return {
        "schema_version": "day24-l3a-output-v2", "case_id": case_id,
        "assessment": {"primary_issue": "late_delivery_seller", "case_status": "action_required",
                       "confidence": 0.85},
        "affected_entities": {"order_ids": ["o1"], "item_ids": [], "seller_ids": ["s1"],
                              "payment_references": [], "shipment_ids": []},
        "root_cause_analysis": {"ranked_causes": [{"cause_code": "SELLER_LATE", "rank": 1}],
                                "responsible_parties": [
                                    {"party_type": "seller", "party_id": "s1"}]},
        "evidence_refs": refs,
        "data_conflicts": [{"field": "delivery_date", "sources": ["order", "shipment"],
                            "selected_source": "shipment",
                            "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"}] * conflicts,
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 12.5,
                                 "refund_lines": [{"reason_code": "FREIGHT", "amount_brl": 12.5,
                                                   "entity_id": "o1"}]},
        "resolution_actions": ["REFUND_FREIGHT"],
    }


def _event(case_id: str, n: int, event_type: str, actor: str, **extra: Any) -> dict[str, Any]:
    return {"schema_version": "day24-trace-event-v1", "event_id": f"evt_test{n:012d}",
            "case_id": case_id, "event_type": event_type,
            "occurred_at": f"2026-12-10T09:00:{n:02d}Z", "actor": actor, **extra}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    (tmp_path / "outputs" / "CASE_A.json").write_text(
        json.dumps(_output("CASE_A", [LINKED, UNLINKED_REF], conflicts=1)), encoding="utf-8")
    (tmp_path / "outputs" / "CASE_B.json").write_text(
        json.dumps(_output("CASE_B", [])), encoding="utf-8")
    events = [
        _event("CASE_A", 1, "case_received", "coordinator"),
        _event("CASE_A", 2, "task_assigned", "coordinator", target="order-agent",
               decision_code="LOOKUP_ORDER"),
        _event("CASE_A", 3, "tool_result_consumed", "order-agent", tool_name="get_order",
               evidence_refs=[LINKED]),
        _event("CASE_A", 4, "verification_completed", "verifier", decision_code="PASS"),
        _event("CASE_B", 5, "case_received", "coordinator"),
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    # A secret next to outputs/ that path traversal would try to reach.
    (tmp_path / "secrets.json").write_text('{"MCP_API_KEY": "sk-team-nope"}', encoding="utf-8")
    return tmp_path


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_tools_carry_ui_meta(root: Path) -> None:
    async def scenario() -> dict[str, Any]:
        async with Client(build_server(root)) as client:
            return {tool.name: tool for tool in (await client.list_tools()).tools}

    tools = run(scenario())
    assert {"review_case", "flag_case", "list_cases", "list_flagged"} <= set(tools)
    assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
    assert tools["flag_case"].meta["ui"]["resourceUri"] == UI_URI
    assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
    assert "app" not in (tools["list_cases"].meta or {}).get("ui", {}).get("visibility", [])


def test_ui_resource_is_self_contained_html(root: Path) -> None:
    async def scenario() -> Any:
        async with Client(build_server(root)) as client:
            return await client.read_resource(UI_URI)

    contents = run(scenario()).contents[0]
    assert contents.mime_type == APP_MIME_TYPE
    html = contents.text
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "ui/initialize" in html and "ui/notifications/size-changed" in html
    assert "event.source !== host" in html
    assert "innerHTML" not in html                      # render with textContent only
    assert "<script src" not in html and "http://" not in html and "https://" not in html


def test_review_case_detects_unlinked_evidence(root: Path) -> None:
    async def scenario() -> Any:
        async with Client(build_server(root)) as client:
            return await client.call_tool("review_case", {"case_id": "CASE_A"})

    result = run(scenario())
    assert not result.is_error
    view = result.structured_content
    by_ref = {e["evidence_ref"]: e for e in view["evidence"]}
    assert by_ref[LINKED]["linked"] and by_ref[LINKED]["consumed_by"] == ["order-agent"]
    assert not by_ref[UNLINKED_REF]["linked"]
    assert by_ref[UNLINKED_REF]["consumed_by"] == [UNLINKED]
    assert view["unlinked_evidence_refs"] == [UNLINKED_REF]
    assert "UNLINKED_EVIDENCE" in view["review_reasons"]
    assert "SOURCE_CONFLICT" in view["review_reasons"]
    assert [e["event_type"] for e in view["timeline"]] == [
        "case_received", "task_assigned", "tool_result_consumed", "verification_completed"]
    assert view["financial_resolution"]["refund_lines"][0]["amount_brl"] == 12.5
    # Hosts without MCP Apps still get a meaningful text answer.
    text = result.content[0].text
    assert "late_delivery_seller" in text and "unlinked: 1" in text


@pytest.mark.parametrize("bad", ["../secrets", "..\\secrets", "CASE_A/../../secrets",
                                 "case_a", "", "A" * 80])
def test_bad_case_id_is_rejected(root: Path, bad: str) -> None:
    async def scenario() -> list[Any]:
        async with Client(build_server(root)) as client:
            return [await client.call_tool("review_case", {"case_id": bad}),
                    await client.call_tool("flag_case", {"case_id": bad,
                                                         "reason_code": "NEEDS_SECOND_REVIEW"})]

    for result in run(scenario()):
        assert result.is_error
        assert "invalid case_id" in result.content[0].text
        assert "sk-team" not in result.content[0].text
    assert not (root / "review" / "flags.jsonl").exists()


def test_flag_case_is_idempotent_and_never_touches_outputs(root: Path) -> None:
    before = {p.name: p.read_bytes() for p in (root / "outputs").iterdir()}

    async def scenario() -> list[Any]:
        async with Client(build_server(root)) as client:
            first = await client.call_tool(
                "flag_case", {"case_id": "CASE_A", "reason_code": "WRONG_REFUND_AMOUNT"})
            second = await client.call_tool(
                "flag_case", {"case_id": "CASE_A", "reason_code": "WRONG_REFUND_AMOUNT"})
            other = await client.call_tool(
                "flag_case", {"case_id": "CASE_A", "reason_code": "NEEDS_SECOND_REVIEW"})
            bad_reason = await client.call_tool(
                "flag_case", {"case_id": "CASE_A", "reason_code": "lowercase"})
            missing = await client.call_tool(
                "flag_case", {"case_id": "CASE_Z", "reason_code": "NEEDS_SECOND_REVIEW"})
            flagged = await client.call_tool("list_flagged", {})
            review = await client.call_tool("review_case", {"case_id": "CASE_A"})
            return [first, second, other, bad_reason, missing, flagged, review]

    first, second, other, bad_reason, missing, flagged, review = run(scenario())
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    assert other.structured_content["created"] is True
    assert bad_reason.is_error and missing.is_error
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["reason_code"] for x in lines] == [
        "WRONG_REFUND_AMOUNT", "NEEDS_SECOND_REVIEW"]
    assert flagged.structured_content["count"] == 2
    assert len(review.structured_content["flags"]) == 2
    assert {p.name: p.read_bytes() for p in (root / "outputs").iterdir()} == before


def test_concurrent_duplicate_flags_write_one_line(root: Path) -> None:
    async def scenario() -> None:
        async with Client(build_server(root)) as client:
            await asyncio.gather(*[
                client.call_tool("flag_case", {"case_id": "CASE_B",
                                               "reason_code": "NEEDS_SECOND_REVIEW"})
                for _ in range(5)])

    run(scenario())
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1


def test_list_cases_for_model(root: Path) -> None:
    async def scenario() -> Any:
        async with Client(build_server(root)) as client:
            return await client.call_tool("list_cases", {})

    result = run(scenario())
    rows = result.structured_content["cases"]
    assert [r["case_id"] for r in rows] == ["CASE_A", "CASE_B"]
    assert rows[0]["data_conflicts"] == 1 and rows[1]["refund_brl"] == 12.5
