"""`case-review`: an MCP Apps server for a human to review agent outputs before submission.

Read-only over ``outputs/`` and ``traces/``. It never calls the Evidence Gateway and never creates
or edits an ``ev_...`` reference. The only thing it writes is ``review/flags.jsonl``.

Tools:
- ``review_case(case_id)``  (model + app) bound to ``ui://case-review/review.html``
- ``flag_case(case_id, reason_code)``  (app only) idempotent append to ``review/flags.jsonl``
- ``list_cases()`` / ``list_flagged()``  (model)

Run: ``python -m case_review.server --root . [--http --port 8020]`` (from ``advanced/``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent

UI_URI = "ui://case-review/review.html"
# Same rule as student_agent.cases.CASE_ID_PATTERN (kept local so this package stands alone).
CASE_ID_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9_-]{2,63}$")
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
UNLINKED = "không liên kết"

# When a human should look before money moves (discussion question 2).
REVIEW_CONFIDENCE_BELOW = 0.6
REVIEW_REFUND_FROM_BRL = 200.0

HTML_PATH = Path(__file__).with_name("review.html")


class ReviewError(ValueError):
    """Bad input from the caller; surfaced as a tool error, never as a traceback."""


class CaseStore:
    """Read-only access to one repository's outputs and trace, plus the flags file."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.outputs_dir = self.root / "outputs"
        self.trace_path = self.root / "traces" / "trace.jsonl"
        self.flags_path = self.root / "review" / "flags.jsonl"
        self._flag_lock = asyncio.Lock()

    # -- validation ------------------------------------------------------------------------
    @staticmethod
    def check_case_id(case_id: str) -> str:
        if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
            raise ReviewError(f"invalid case_id {case_id!r}")
        return case_id

    @staticmethod
    def check_reason_code(reason_code: str) -> str:
        if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
            raise ReviewError(f"invalid reason_code {reason_code!r}: use ^[A-Z][A-Z0-9_]{{2,79}}$")
        return reason_code

    # -- reads -----------------------------------------------------------------------------
    def case_ids(self) -> list[str]:
        if not self.outputs_dir.is_dir():
            return []
        return sorted(p.stem for p in self.outputs_dir.glob("*.json")
                      if CASE_ID_PATTERN.fullmatch(p.stem))

    def output(self, case_id: str) -> dict[str, Any]:
        self.check_case_id(case_id)
        path = (self.outputs_dir / f"{case_id}.json").resolve()
        if path.parent != self.outputs_dir.resolve():  # defence in depth after the regex
            raise ReviewError(f"invalid case_id {case_id!r}")
        if not path.is_file():
            raise ReviewError(f"no output for {case_id}: run `day24 run` first")
        return json.loads(path.read_text(encoding="utf-8"))

    def trace(self, case_id: str) -> list[dict[str, Any]]:
        self.check_case_id(case_id)
        if not self.trace_path.is_file():
            return []
        events = []
        for line in self.trace_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                event = json.loads(line)
                if event.get("case_id") == case_id:
                    events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        return [json.loads(line) for line in
                self.flags_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # -- the review view -------------------------------------------------------------------
    def review(self, case_id: str) -> dict[str, Any]:
        output = self.output(case_id)
        events = self.trace(case_id)
        consumed_by: dict[str, list[dict[str, str]]] = {}
        for event in events:
            if event.get("event_type") == "tool_result_consumed":
                for ref in event.get("evidence_refs") or []:
                    consumed_by.setdefault(ref, []).append(
                        {"agent": event.get("actor", "?"), "tool": event.get("tool_name") or "?"})
        evidence = []
        for ref in output.get("evidence_refs", []):
            uses = consumed_by.get(ref, [])
            evidence.append({
                "evidence_ref": ref,
                "linked": bool(uses),
                "consumed_by": sorted({u["agent"] for u in uses}) or [UNLINKED],
                "tools": sorted({u["tool"] for u in uses}),
            })
        timeline = [{
            "occurred_at": e.get("occurred_at"), "actor": e.get("actor"),
            "event_type": e.get("event_type"), "decision_code": e.get("decision_code"),
            "target": e.get("target"), "tool_name": e.get("tool_name"),
        } for e in sorted(events, key=lambda e: e.get("occurred_at", ""))]

        assessment = output.get("assessment", {})
        money = output.get("financial_resolution", {})
        refund = float(money.get("recommended_refund_brl") or 0)
        reasons = []
        if float(assessment.get("confidence") or 0) < REVIEW_CONFIDENCE_BELOW:
            reasons.append("LOW_CONFIDENCE")
        if refund >= REVIEW_REFUND_FROM_BRL:
            reasons.append("HIGH_REFUND_AMOUNT")
        if output.get("data_conflicts"):
            reasons.append("SOURCE_CONFLICT")
        unlinked = [e["evidence_ref"] for e in evidence if not e["linked"]]
        if unlinked:
            reasons.append("UNLINKED_EVIDENCE")
        return {
            "case_id": case_id,
            "assessment": assessment,
            "financial_resolution": {
                "currency": money.get("currency", "BRL"),
                "recommended_refund_brl": refund,
                "refund_lines": money.get("refund_lines", []),
            },
            "responsible_parties": output.get("root_cause_analysis", {})
            .get("responsible_parties", []),
            "ranked_causes": output.get("root_cause_analysis", {}).get("ranked_causes", []),
            "resolution_actions": output.get("resolution_actions", []),
            "data_conflicts": output.get("data_conflicts", []),
            "timeline": timeline,
            "evidence": evidence,
            "unlinked_evidence_refs": unlinked,
            "review_reasons": reasons,
            "flags": [f for f in self.flags() if f.get("case_id") == case_id],
        }

    # -- the only write --------------------------------------------------------------------
    async def flag(self, case_id: str, reason_code: str) -> tuple[dict[str, Any], bool]:
        self.check_case_id(case_id)
        self.check_reason_code(reason_code)
        self.output(case_id)  # only cases that exist can be flagged
        async with self._flag_lock:
            for existing in self.flags():
                if (existing.get("case_id"), existing.get("reason_code")) == (case_id, reason_code):
                    return existing, False
            record = {"case_id": case_id, "reason_code": reason_code,
                      "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z")}
            self.flags_path.parent.mkdir(parents=True, exist_ok=True)
            with self.flags_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            return record, True


def _summary(view: dict[str, Any]) -> str:
    """Plain-text fallback for hosts that do not render MCP Apps."""
    a, money = view["assessment"], view["financial_resolution"]
    parties = ", ".join(f"{p['party_type']}:{p['party_id'] or '-'}"
                        for p in view["responsible_parties"]) or "-"
    lines = [
        f"{view['case_id']}: {a.get('primary_issue')} / {a.get('case_status')} "
        f"(confidence {a.get('confidence')})",
        f"Refund: {money['recommended_refund_brl']:.2f} {money['currency']} "
        f"in {len(money['refund_lines'])} line(s); responsible: {parties}",
        f"Data conflicts: {len(view['data_conflicts'])}; trace events: {len(view['timeline'])}",
        f"Evidence refs: {len(view['evidence'])}, unlinked: {len(view['unlinked_evidence_refs'])}",
        "Review reasons: " + (", ".join(view["review_reasons"]) or "none"),
    ]
    for item in view["evidence"]:
        lines.append(f"  {item['evidence_ref']} <- {', '.join(item['consumed_by'])}")
    return "\n".join(lines)


def _error(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


def build_server(root: Path) -> MCPServer:
    store = CaseStore(root)
    apps = Apps()

    @apps.tool(
        resource_uri=UI_URI, visibility=["model", "app"], name="review_case",
        description="Review one case: assessment, refund lines, responsible parties, data "
        "conflicts, trace timeline and which agent consumed each evidence_ref.",
    )
    def review_case(case_id: str) -> CallToolResult:
        try:
            view = store.review(case_id)
        except ReviewError as exc:
            return _error(str(exc))
        return CallToolResult(content=[TextContent(type="text", text=_summary(view))],
                              structured_content=view)

    @apps.tool(
        resource_uri=UI_URI, visibility=["app"], name="flag_case",
        description="Mark a case for a second look (UI only). Idempotent per "
        "(case_id, reason_code); writes review/flags.jsonl, never outputs/.",
    )
    async def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        try:
            record, created = await store.flag(case_id, reason_code)
        except ReviewError as exc:
            return _error(str(exc))
        verb = "flagged" if created else "already flagged"
        return CallToolResult(
            content=[TextContent(type="text", text=f"{case_id} {verb} as {reason_code}")],
            structured_content={"flag": record, "created": created},
        )

    apps.add_html_resource(UI_URI, HTML_PATH.read_text(encoding="utf-8"),
                           name="case-review", title="Case review",
                           description="Human review screen for one investigated case",
                           prefers_border=True)

    server = MCPServer(
        "case-review",
        instructions="Read-only review of day24 outputs and traces. Use list_cases to find a "
        "case, review_case to open it; flagging is done by the human in the UI.",
        extensions=[apps],
    )

    @server.tool(description="List investigated cases with issue, status, refund, confidence.")
    def list_cases() -> CallToolResult:
        rows = []
        for case_id in store.case_ids():
            out = store.output(case_id)
            a = out.get("assessment", {})
            rows.append({
                "case_id": case_id, "primary_issue": a.get("primary_issue"),
                "case_status": a.get("case_status"), "confidence": a.get("confidence"),
                "refund_brl": out.get("financial_resolution", {}).get("recommended_refund_brl"),
                "data_conflicts": len(out.get("data_conflicts", [])),
            })
        text = "\n".join(f"{r['case_id']} {r['primary_issue']} {r['case_status']} "
                         f"{r['refund_brl']} BRL" for r in rows) or "no outputs"
        return CallToolResult(content=[TextContent(type="text", text=text)],
                              structured_content={"cases": rows, "count": len(rows)})

    @server.tool(description="List cases a human flagged in the review UI.")
    def list_flagged() -> CallToolResult:
        flags = store.flags()
        text = "\n".join(f"{f['case_id']} {f['reason_code']} {f['flagged_at']}"
                         for f in flags) or "no flagged cases"
        return CallToolResult(content=[TextContent(type="text", text=text)],
                              structured_content={"flags": flags, "count": len(flags)})

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="case-review MCP Apps server")
    parser.add_argument("--root", default=".", help="day24 repository root (outputs/, traces/)")
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP, not stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8020)
    args = parser.parse_args()
    server = build_server(Path(args.root))
    if args.http:
        import uvicorn

        uvicorn.run(server.streamable_http_app(), host=args.host, port=args.port,
                    log_level="warning")
    else:
        server.run()


if __name__ == "__main__":
    main()
