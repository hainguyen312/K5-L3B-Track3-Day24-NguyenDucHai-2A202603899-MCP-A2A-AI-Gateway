"""Day 24 multi-agent complaint investigation.

Coordinator reads the complaint, assigns work to specialist agents (order, payment, shipment,
refund, policy), merges their findings into one output and hands it to a verifier before the
CLI writes it. Every fact comes from the MCP Evidence Gateway; every conclusion cites the
``evidence_ref`` the gateway issued for it. Business rules come from ``get_policy``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

COORDINATOR = "coordinator"
ORDER_AGENT = "order-agent"
PAYMENT_AGENT = "payment-agent"
SHIPMENT_AGENT = "shipment-agent"
REFUND_AGENT = "refund-agent"
POLICY_AGENT = "policy-agent"
VERIFIER = "verifier"

# Which tools each agent may call: an agent never reaches outside its domain.
TOOL_PERMISSIONS: dict[str, frozenset[str]] = {
    ORDER_AGENT: frozenset({"get_order", "get_order_items"}),
    PAYMENT_AGENT: frozenset({"get_payments"}),
    SHIPMENT_AGENT: frozenset({"get_shipment"}),
    REFUND_AGENT: frozenset({"get_refunds"}),
    POLICY_AGENT: frozenset({"get_policy"}),
}

CENT = 0.01
HIGH_CONFIDENCE = 0.92
CONFLICT_CONFIDENCE = 0.85
LOW_CONFIDENCE = 0.3
DOWNGRADED_CONFIDENCE = 0.4

# --- complaint reading (rules only: the message is a claim, never a fact) ----------------------
INTENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("UNAVAILABLE", re.compile(r"unavailable|out of stock", re.I)),
    ("CANCELED", re.compile(r"cancel", re.I)),
    ("PAYMENT", re.compile(
        r"charged|charge|payment|amount taken|paid more|double", re.I)),
    ("DELIVERY", re.compile(
        r"late|after the promised|never received|not received|arrived|delivery", re.I)),
]


def read_intents(message: str) -> list[str]:
    """Coarse hypotheses about what the customer is complaining about, in priority order."""
    return [name for name, pattern in INTENT_PATTERNS if pattern.search(message)]


def _money(value: float) -> float:
    return round(float(value) + 1e-9, 2)


def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00").replace(" ", "T"))


# --- message envelope between agents ----------------------------------------------------------
@dataclass
class Finding:
    """What a specialist hands back to the coordinator: a decision code, facts and refs."""

    agent: str
    code: str
    facts: dict[str, Any] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)  # tool name -> evidence_ref


@dataclass
class CaseContext:
    """Per-case state. Created inside solve_case, so evidence never leaks across cases."""

    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    received: dict[str, str] = field(default_factory=dict)  # evidence_ref -> tool name

    @property
    def cid(self) -> str:
        return self.case["case_id"]

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor=COORDINATOR,
                        target=agent, decision_code=code)

    def handoff(self, finding: Finding) -> Finding:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=finding.agent,
                        target=COORDINATOR, decision_code=finding.code,
                        evidence_refs=list(dict.fromkeys(finding.refs.values())) or None)
        return finding

    async def fetch(self, agent: str, tool: str, **arguments: str) -> dict[str, Any]:
        """Call one MCP tool on behalf of ``agent`` and record that the agent consumed it."""
        if tool not in TOOL_PERMISSIONS.get(agent, frozenset()):
            raise PermissionError(f"{agent} may not call {tool}")
        evidence = await self.gateway.call(tool, case_id=self.cid, **arguments)
        ref = evidence["evidence_ref"]
        self.received[ref] = tool
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[ref])
        return evidence


# --- specialist agents ------------------------------------------------------------------------
async def order_agent_lookup(ctx: CaseContext, order_id: str) -> Finding:
    ctx.assign(ORDER_AGENT, "LOOKUP_ORDER")
    evidence = await ctx.fetch(ORDER_AGENT, "get_order", order_id=order_id)
    data = evidence["data"]
    if data.get("found") is False:
        return ctx.handoff(Finding(ORDER_AGENT, "ORDER_NOT_FOUND", {"order_id": order_id},
                                   {"get_order": evidence["evidence_ref"]}))
    return ctx.handoff(Finding(ORDER_AGENT, "ORDER_FOUND", {"order": data},
                               {"get_order": evidence["evidence_ref"]}))


async def order_agent_items(ctx: CaseContext, order_id: str) -> Finding:
    ctx.assign(ORDER_AGENT, "LIST_ORDER_ITEMS")
    evidence = await ctx.fetch(ORDER_AGENT, "get_order_items", order_id=order_id)
    items = evidence["data"].get("items") or []
    goods_total = _money(sum(i["price"] + i["freight_value"] for i in items))
    freight_total = _money(sum(i["freight_value"] for i in items))
    limits = [_ts(i.get("shipping_limit_date")) for i in items]
    latest_limit = max((x for x in limits if x), default=None)
    facts = {
        "items": items,
        "item_ids": [i["item_id"] for i in items],
        "seller_ids": list(dict.fromkeys(i["seller_id"] for i in items)),
        "goods_total": goods_total,
        "freight_total": freight_total,
        "latest_shipping_limit": latest_limit,
    }
    code = "ITEMS_FOUND" if items else "NO_ITEMS"
    return ctx.handoff(Finding(ORDER_AGENT, code, facts,
                               {"get_order_items": evidence["evidence_ref"]}))


async def payment_agent(ctx: CaseContext, order_id: str, goods_total: float | None) -> Finding:
    ctx.assign(PAYMENT_AGENT, "CHECK_PAYMENTS")
    evidence = await ctx.fetch(PAYMENT_AGENT, "get_payments", order_id=order_id)
    payments = evidence["data"].get("payments") or []
    captured = [p for p in payments if p.get("status", "captured") == "captured"]
    total = _money(sum(p["payment_value"] for p in captured))

    # Duplicate: same authorization_id AND same amount captured more than once.
    seen: dict[tuple[str, float], dict[str, Any]] = {}
    duplicates: list[dict[str, Any]] = []
    for p in sorted(captured, key=lambda p: p.get("payment_sequential", 0)):
        key = (p.get("authorization_id"), _money(p["payment_value"]))
        if key in seen:
            duplicates.append(p)
        else:
            seen[key] = p

    facts: dict[str, Any] = {
        "captured": captured, "captured_total": total,
        "payment_references": [p["payment_reference"] for p in captured],
        "duplicates": duplicates,
    }
    if not captured:
        code = "NO_CAPTURE"
    elif duplicates:
        code = "DUPLICATE_CAPTURE"
    elif goods_total is None:
        code = "CAPTURED"
    elif total > goods_total + CENT:
        code = "OVERCHARGE"
        facts["overcharge"] = _money(total - goods_total)
    elif len(captured) > 1 and abs(total - goods_total) <= CENT:
        code = "VALID_SPLIT"
    elif abs(total - goods_total) <= CENT:
        code = "AMOUNT_MATCHES"
    else:
        code = "UNDERCHARGE"
    return ctx.handoff(Finding(PAYMENT_AGENT, code, facts,
                               {"get_payments": evidence["evidence_ref"]}))


async def refund_agent(ctx: CaseContext, order_id: str) -> Finding:
    ctx.assign(REFUND_AGENT, "CHECK_REFUNDS")
    evidence = await ctx.fetch(REFUND_AGENT, "get_refunds", order_id=order_id)
    refunds = evidence["data"].get("refunds") or []
    statuses = {r.get("status") for r in refunds}
    if not refunds:
        code = "NO_REFUND"
    elif "failed" in statuses:
        code = "REFUND_FAILED"
    elif "pending" in statuses:
        code = "REFUND_PENDING"
    else:
        code = "REFUND_OTHER"
    return ctx.handoff(Finding(REFUND_AGENT, code, {"refunds": refunds},
                               {"get_refunds": evidence["evidence_ref"]}))


async def shipment_agent(ctx: CaseContext, order_id: str, order: dict[str, Any]) -> Finding:
    ctx.assign(SHIPMENT_AGENT, "CHECK_SHIPMENT")
    evidence = await ctx.fetch(SHIPMENT_AGENT, "get_shipment", order_id=order_id)
    ship = evidence["data"]
    refs = {"get_shipment": evidence["evidence_ref"]}
    if ship.get("found") is False:
        return ctx.handoff(Finding(SHIPMENT_AGENT, "NO_SHIPMENT", {"shipment": None}, refs))

    # Field-level comparison of the two sources; the policy agent decides which one wins.
    conflicts = []
    pairs = (
        ("delivery_date", "order_delivered_customer_date", "delivered_at"),
        ("handed_to_carrier_date", "order_delivered_carrier_date", "handed_to_carrier_at"),
        ("estimated_delivery_date", "order_estimated_delivery_date", "estimated_delivery_date"),
    )
    for name, order_key, ship_key in pairs:
        left, right = order.get(order_key), ship.get(ship_key)
        if left and right and left != right:
            conflicts.append({"field": name, "order": left, "shipment": right})
    code = "SHIPMENT_CONFLICT" if conflicts else "SHIPMENT_FOUND"
    return ctx.handoff(Finding(SHIPMENT_AGENT, code,
                               {"shipment": ship, "conflicts": conflicts}, refs))


async def policy_agent(ctx: CaseContext, topic: str, decision: str) -> Finding:
    ctx.assign(POLICY_AGENT, f"LOOKUP_POLICY_{topic.upper()}")
    evidence = await ctx.fetch(POLICY_AGENT, "get_policy", topic=topic)
    ref = evidence["evidence_ref"]
    ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor=POLICY_AGENT,
                   decision_code=decision, evidence_refs=[ref])
    return ctx.handoff(Finding(POLICY_AGENT, f"POLICY_{topic.upper()}", evidence["data"],
                               {f"get_policy:{topic}": ref}))


# --- output assembly --------------------------------------------------------------------------
@dataclass
class Draft:
    primary_issue: str
    case_status: str
    confidence: float
    causes: list[str]
    parties: list[tuple[str, str | None]]
    refund_lines: list[tuple[str, float, str | None]] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)
    order_ids: list[str] = field(default_factory=list)
    item_ids: list[str] = field(default_factory=list)
    seller_ids: list[str] = field(default_factory=list)
    payment_references: list[str] = field(default_factory=list)
    shipment_ids: list[str] = field(default_factory=list)
    data_conflicts: list[dict[str, Any]] = field(default_factory=list)

    def to_output(self, case_id: str) -> dict[str, Any]:
        lines = [{"reason_code": code, "amount_brl": _money(amount), "entity_id": entity}
                 for code, amount, entity in self.refund_lines]
        uniq = lambda values: list(dict.fromkeys(v for v in values if v))  # noqa: E731
        return {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": case_id,
            "assessment": {"primary_issue": self.primary_issue,
                           "case_status": self.case_status,
                           "confidence": round(self.confidence, 2)},
            "affected_entities": {
                "order_ids": uniq(self.order_ids), "item_ids": uniq(self.item_ids),
                "seller_ids": uniq(self.seller_ids),
                "payment_references": uniq(self.payment_references),
                "shipment_ids": uniq(self.shipment_ids),
            },
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": c, "rank": n}
                                  for n, c in enumerate(uniq(self.causes)[:5], 1)],
                "responsible_parties": [{"party_type": t, "party_id": i}
                                        for t, i in dict.fromkeys(self.parties)],
            },
            "evidence_refs": uniq(self.refs)[:30],
            "data_conflicts": self.data_conflicts[:5],
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": _money(sum(line["amount_brl"] for line in lines)),
                "refund_lines": lines,
            },
            "resolution_actions": uniq(self.actions)[:8],
        }


def insufficient(order_id: str | None, refs: list[str], cause: str) -> Draft:
    return Draft(
        primary_issue="insufficient_evidence", case_status="needs_investigation",
        confidence=LOW_CONFIDENCE, causes=[cause], parties=[("unknown", None)],
        actions=["REQUEST_ORDER_DETAILS_FROM_CUSTOMER", "ESCALATE_TO_MANUAL_REVIEW"],
        refs=refs, order_ids=[order_id] if order_id else [],
    )


# --- coordinator flows ------------------------------------------------------------------------
async def resolve_canceled_or_unavailable(
    ctx: CaseContext, order_id: str, order: Finding
) -> Draft:
    status = order.facts["order"].get("order_status")
    base_refs = [order.refs["get_order"]]

    refund = await refund_agent(ctx, order_id)
    if refund.code in ("REFUND_FAILED", "REFUND_PENDING"):
        sla = await policy_agent(ctx, "refund_sla", refund.code)
        refunds = refund.facts["refunds"]
        refs = [*base_refs, refund.refs["get_refunds"], sla.refs["get_policy:refund_sla"]]
        pay_refs = [r.get("payment_reference") for r in refunds]
        if refund.code == "REFUND_FAILED":
            failed = [r for r in refunds if r.get("status") == "failed"]
            return Draft(
                primary_issue="refund_failed", case_status="action_required",
                confidence=HIGH_CONFIDENCE, causes=["REFUND_FAILED_AT_PAYMENT_PROVIDER"],
                parties=[("payment_provider", None)],
                refund_lines=[("REISSUE_FAILED_REFUND", r["amount"], r["refund_id"])
                              for r in failed],
                actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"], refs=refs,
                order_ids=[order_id], payment_references=pay_refs,
            )
        # Pending: inside the SLA there is nothing new to pay, only the expected date to share.
        received = _ts(ctx.case.get("received_at"))
        pending = [r for r in refunds if r.get("status") == "pending"]
        overdue = any(received and _ts(r.get("expected_by")) and
                      received.replace(tzinfo=None) > _ts(r["expected_by"]) for r in pending)
        return Draft(
            primary_issue="refund_pending",
            case_status="needs_investigation" if overdue else "no_action",
            confidence=CONFLICT_CONFIDENCE if overdue else HIGH_CONFIDENCE,
            causes=["REFUND_PAST_SLA" if overdue else "REFUND_IN_PROGRESS_WITHIN_SLA"],
            parties=[("payment_provider", None)] if overdue else [("platform", None)],
            actions=(["ESCALATE_REFUND_PAST_SLA"] if overdue
                     else ["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"]),
            refs=refs, order_ids=[order_id], payment_references=pay_refs,
        )

    items = await order_agent_items(ctx, order_id) if status == "unavailable" else None
    payment = await payment_agent(ctx, order_id, None)
    refs = [*base_refs, payment.refs["get_payments"]]
    if items is not None:
        refs.append(items.refs["get_order_items"])
    issue = "unavailable_order_paid" if status == "unavailable" else "canceled_order_paid"
    if payment.code == "NO_CAPTURE":
        # Nothing was taken: the "charged" claim is contradicted by the payment record.
        return Draft(
            primary_issue="unsupported_claim", case_status="no_action",
            confidence=CONFLICT_CONFIDENCE, causes=["NO_CAPTURED_PAYMENT"],
            parties=[("customer", None)], actions=["EXPLAIN_EVIDENCE_TO_CUSTOMER"],
            refs=refs, order_ids=[order_id],
        )
    policy = await policy_agent(ctx, "refund", issue.upper())
    refs.append(policy.refs["get_policy:refund"])
    return Draft(
        primary_issue=issue, case_status="action_required", confidence=HIGH_CONFIDENCE,
        causes=["ORDER_UNAVAILABLE_PAYMENT_CAPTURED" if status == "unavailable"
                else "ORDER_CANCELED_PAYMENT_CAPTURED"],
        parties=[("platform", None)],
        refund_lines=[("FULL_REFUND_CAPTURED_AMOUNT", payment.facts["captured_total"], order_id)],
        actions=["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"], refs=refs,
        order_ids=[order_id], item_ids=items.facts["item_ids"] if items else [],
        seller_ids=items.facts["seller_ids"] if items else [],
        payment_references=payment.facts["payment_references"],
    )


async def resolve_payment(
    ctx: CaseContext, order_id: str, order: Finding, *, allow_unsupported: bool = True
) -> Draft | None:
    items = await order_agent_items(ctx, order_id)
    payment = await payment_agent(ctx, order_id, items.facts["goods_total"])
    refs = [order.refs["get_order"], payment.refs["get_payments"]]
    common = {"order_ids": [order_id], "payment_references": payment.facts["payment_references"]}

    if payment.code == "DUPLICATE_CAPTURE":
        policy = await policy_agent(ctx, "payments", "DUPLICATE_CAPTURE")
        dups = payment.facts["duplicates"]
        return Draft(
            primary_issue="duplicate_charge", case_status="action_required",
            confidence=HIGH_CONFIDENCE, causes=["DUPLICATE_CAPTURE_SAME_AUTHORIZATION"],
            parties=[("payment_provider", None)],
            refund_lines=[("DUPLICATE_CAPTURE", p["payment_value"], p["payment_reference"])
                          for p in dups],
            actions=["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
            refs=[*refs, policy.refs["get_policy:payments"]], **common,
        )
    refs.append(items.refs["get_order_items"])
    common["item_ids"] = items.facts["item_ids"]
    if payment.code == "OVERCHARGE":
        policy = await policy_agent(ctx, "payments", "OVERCHARGE")
        captured = payment.facts["captured"]
        entity = captured[0]["payment_reference"] if len(captured) == 1 else order_id
        return Draft(
            primary_issue="payment_mismatch", case_status="action_required",
            confidence=HIGH_CONFIDENCE, causes=["CAPTURED_TOTAL_ABOVE_ORDER_TOTAL"],
            parties=[("platform", None)],
            refund_lines=[("OVERCHARGE_DIFFERENCE", payment.facts["overcharge"], entity)],
            actions=["REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"],
            refs=[*refs, policy.refs["get_policy:payments"]], **common,
        )
    if payment.code == "VALID_SPLIT":
        policy = await policy_agent(ctx, "payments", "VALID_SPLIT_PAYMENT")
        return Draft(
            primary_issue="valid_split_payment", case_status="no_action",
            confidence=HIGH_CONFIDENCE, causes=["SPLIT_PAYMENT_MATCHES_ORDER_TOTAL"],
            parties=[("customer", None)], actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"],
            refs=[*refs, policy.refs["get_policy:payments"]], **common,
        )
    if not allow_unsupported:
        return None
    policy = await policy_agent(ctx, "payments", "PAYMENT_MATCHES_ORDER")
    return Draft(
        primary_issue="unsupported_claim", case_status="no_action",
        confidence=CONFLICT_CONFIDENCE, causes=["PAYMENT_MATCHES_ORDER_TOTAL"],
        parties=[("customer", None)], actions=["EXPLAIN_EVIDENCE_TO_CUSTOMER"],
        refs=[*refs, policy.refs["get_policy:payments"]], **common,
    )


async def resolve_delivery(
    ctx: CaseContext, order_id: str, order: Finding, *, allow_unsupported: bool = True
) -> Draft | None:
    order_data = order.facts["order"]
    shipment = await shipment_agent(ctx, order_id, order_data)
    refs = [order.refs["get_order"], shipment.refs["get_shipment"]]
    ship = shipment.facts.get("shipment")
    conflicts_out: list[dict[str, Any]] = []
    confidence = HIGH_CONFIDENCE

    delivered = _ts(order_data.get("order_delivered_customer_date"))
    estimated = _ts(order_data.get("order_estimated_delivery_date"))
    handed = _ts(order_data.get("order_delivered_carrier_date"))
    if ship:
        delivered = _ts(ship.get("delivered_at")) or delivered
        estimated = _ts(ship.get("estimated_delivery_date")) or estimated
        handed = _ts(ship.get("handed_to_carrier_at")) or handed
    else:
        confidence = CONFLICT_CONFIDENCE  # only the order record is available

    if shipment.code == "SHIPMENT_CONFLICT":
        sources = await policy_agent(ctx, "data_sources", "RESOLVE_SOURCE_CONFLICT")
        refs.append(sources.refs["get_policy:data_sources"])
        text = " ".join(str(v) for v in sources.facts.values()).lower()
        carrier_wins = "shipment" in text or "carrier" in text
        selected = "shipment" if carrier_wins else "order"
        for conflict in shipment.facts["conflicts"]:
            conflicts_out.append({
                "field": conflict["field"], "sources": ["order", "shipment"],
                "selected_source": selected,
                "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE" if carrier_wins
                else "ORDER_RECORD_AUTHORITATIVE",
            })
        if not carrier_wins:
            delivered = _ts(order_data.get("order_delivered_customer_date")) or delivered
        confidence = CONFLICT_CONFIDENCE

    common = {"order_ids": [order_id],
              "shipment_ids": [ship["shipment_id"]] if ship and ship.get("shipment_id") else []}
    if delivered is None or estimated is None:
        # No delivery date in either source: lateness cannot be decided either way.
        if not allow_unsupported:
            return None
        draft = insufficient(order_id, refs, "DELIVERY_DATE_UNKNOWN")
        draft.shipment_ids, draft.data_conflicts = common["shipment_ids"], conflicts_out
        return draft

    late = delivered.date() > estimated.date()  # calendar days, not hours
    if not late:
        if not allow_unsupported:
            return None
        policy = await policy_agent(ctx, "late_delivery", "DELIVERED_ON_TIME")
        return Draft(
            primary_issue="unsupported_claim", case_status="no_action", confidence=confidence,
            causes=["DELIVERED_ON_OR_BEFORE_ESTIMATE"], parties=[("customer", None)],
            actions=["EXPLAIN_EVIDENCE_TO_CUSTOMER"],
            refs=[*refs, policy.refs["get_policy:late_delivery"]],
            data_conflicts=conflicts_out, **common,
        )

    items = await order_agent_items(ctx, order_id)
    refs.append(items.refs["get_order_items"])
    latest_limit = items.facts["latest_shipping_limit"]
    if ship and ship.get("shipping_limit_date"):
        ship_limit = _ts(ship["shipping_limit_date"])
        latest_limit = max(x for x in (latest_limit, ship_limit) if x)
    seller_late = bool(handed and latest_limit and handed > latest_limit)  # date AND time
    policy = await policy_agent(
        ctx, "late_delivery", "SELLER_LATE_HANDOFF" if seller_late else "CARRIER_DELAY")
    refs.append(policy.refs["get_policy:late_delivery"])
    if seller_late:
        parties = [("seller", s) for s in items.facts["seller_ids"]] or [("seller", None)]
        issue, cause = "late_delivery_seller", "SELLER_HANDED_TO_CARRIER_AFTER_LIMIT"
        action = "FLAG_SELLER_LATE_HANDOFF"
    else:
        carrier = ship.get("carrier_id") if ship else None
        parties = [("logistics_provider", carrier)]
        issue, cause = "late_delivery_logistics", "CARRIER_DELIVERED_AFTER_ESTIMATE"
        action = "OPEN_CARRIER_DELAY_CLAIM"
    freight = items.facts["freight_total"]
    return Draft(
        primary_issue=issue, case_status="action_required", confidence=confidence,
        causes=[cause, "DELIVERED_AFTER_ESTIMATED_DATE"], parties=parties,
        refund_lines=[("LATE_DELIVERY_FREIGHT_REFUND", freight, order_id)] if freight else [],
        actions=["REFUND_FREIGHT", action, "NOTIFY_CUSTOMER"], refs=refs,
        item_ids=items.facts["item_ids"], seller_ids=items.facts["seller_ids"],
        data_conflicts=conflicts_out, **common,
    )


async def coordinate(ctx: CaseContext) -> Draft:
    order_ids = ctx.case.get("referenced_order_ids") or []
    if not order_ids:
        ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor=COORDINATOR,
                       decision_code="NO_ORDER_REFERENCED")
        return insufficient(None, [], "NO_ORDER_REFERENCED")
    order_id = order_ids[0]
    intents = read_intents(ctx.case.get("customer_message", ""))

    order = await order_agent_lookup(ctx, order_id)
    if order.code == "ORDER_NOT_FOUND":
        # Evidence of absence: the cited ref proves the order is not in the source system.
        return insufficient(order_id, [order.refs["get_order"]], "ORDER_NOT_FOUND")

    status = order.facts["order"].get("order_status")
    if status in ("canceled", "unavailable"):
        return await resolve_canceled_or_unavailable(ctx, order_id, order)
    if "PAYMENT" in intents and "DELIVERY" not in intents:
        return await resolve_payment(ctx, order_id, order)  # type: ignore[return-value]
    if "DELIVERY" in intents and "PAYMENT" not in intents:
        return await resolve_delivery(ctx, order_id, order)  # type: ignore[return-value]
    # Unclear complaint about an active order: look for a real problem in both domains.
    found = await resolve_payment(ctx, order_id, order, allow_unsupported=False)
    if found is None:
        found = await resolve_delivery(ctx, order_id, order, allow_unsupported=False)
    if found is None:
        found = await resolve_payment(ctx, order_id, order)
    return found  # type: ignore[return-value]


# --- verifier ---------------------------------------------------------------------------------
def verify(ctx: CaseContext, output: dict[str, Any]) -> dict[str, Any]:
    """Cross-check the draft; downgrade (never embellish) when an invariant fails."""
    problems: list[str] = []
    assessment = output["assessment"]
    money = output["financial_resolution"]
    line_total = _money(sum(line["amount_brl"] for line in money["refund_lines"]))
    if abs(line_total - money["recommended_refund_brl"]) > 0.005:
        problems.append("REFUND_TOTAL_MISMATCH")
    if any(ref not in ctx.received for ref in output["evidence_refs"]):
        problems.append("UNKNOWN_EVIDENCE_REF")
    if not output["evidence_refs"]:
        problems.append("NO_EVIDENCE_CITED")
    status = assessment["case_status"]
    if status == "no_action" and money["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if status == "action_required" and not output["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if assessment["primary_issue"] == "insufficient_evidence" and (
        assessment["confidence"] > 0.5 or money["recommended_refund_brl"] > 0
    ):
        problems.append("INSUFFICIENT_EVIDENCE_TOO_CONFIDENT")
    if not 0 <= assessment["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    referenced = set(ctx.case.get("referenced_order_ids") or [])
    if set(output["affected_entities"]["order_ids"]) - referenced:
        problems.append("ORDER_OUTSIDE_CASE")
    for party in output["root_cause_analysis"]["responsible_parties"]:
        if party["party_type"] == "seller" and party["party_id"] and \
                party["party_id"] not in output["affected_entities"]["seller_ids"]:
            problems.append("SELLER_NOT_IN_ENTITIES")

    if problems:
        output["evidence_refs"] = [r for r in output["evidence_refs"] if r in ctx.received]
        assessment["case_status"] = "needs_investigation"
        assessment["confidence"] = min(assessment["confidence"], DOWNGRADED_CONFIDENCE)
        if "ESCALATE_TO_MANUAL_REVIEW" not in output["resolution_actions"]:
            output["resolution_actions"] = [*output["resolution_actions"],
                                            "ESCALATE_TO_MANUAL_REVIEW"][:8]
    ctx.trace.emit(
        case_id=ctx.cid, event_type="verification_completed", actor=VERIFIER,
        target=COORDINATOR, decision_code="PASS" if not problems else
        ("DOWNGRADED_" + problems[0])[:80],
        evidence_refs=output["evidence_refs"][:20] or None,
        attributes={"primary_issue": assessment["primary_issue"],
                    "checks_failed": len(problems)},
    )
    return output


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator entry point: investigate one complaint and return a verified output.

    ``gateway.call`` raises ``GatewayError`` when a source stays unreachable after retries;
    the CLI then records an ``insufficient_evidence`` fallback for the case (never a guess).
    """
    ctx = CaseContext(case=case, gateway=gateway, trace=trace)
    draft = await coordinate(ctx)
    ctx.trace.emit(case_id=ctx.cid, event_type="handoff", actor=COORDINATOR, target=VERIFIER,
                   decision_code=f"DRAFT_{draft.primary_issue.upper()}"[:80],
                   evidence_refs=list(dict.fromkeys(draft.refs))[:20] or None)
    return verify(ctx, draft.to_output(case["case_id"]))
