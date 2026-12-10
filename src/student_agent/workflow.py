from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .contracts import ContractError
from .fallback import insufficient_evidence_output
from .resilience import GatewayError, ResilientGateway
from .trace import TraceWriter

TOOLS = {
    "get_order": ("order-agent", "order"),
    "get_order_items": ("order-agent", "item"),
    "get_seller": ("order-agent", "seller"),
    "get_payments": ("payment-agent", "payment"),
    "get_shipment": ("shipment-agent", "shipment"),
    "get_refunds": ("refund-agent", "refund"),
    "get_policy": ("policy-agent", "policy"),
}
ZERO = Decimal("0.00")
CENT = Decimal("0.01")
SHIPPING_CLAIM = re.compile(
    r"\b(late|delay\w*|promised date|deliver\w*|never received|not received|shipping)\b"
)
REFUND_STATUS_CLAIM = re.compile(
    r"\b(where is|haven.t received|haven.t got|waiting for|status of|still awaiting)\b"
)


class EvidenceGap(ValueError):
    """The evidence does not support a complete decision."""


def money(value: Any) -> Decimal:
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and amount >= ZERO:
            return amount.quantize(CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        pass
    raise EvidenceGap("INVALID_MONEY")


def timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def unique_ids(values: Iterable[Any]) -> list[str]:
    return list(
        dict.fromkeys(value for value in values if isinstance(value, str) and 0 < len(value) <= 128)
    )[:20]


def rows(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = data.get(key)
    if data.get("found") is False or not isinstance(value, list):
        raise EvidenceGap("MISSING_" + key.upper())
    if any(not isinstance(row, dict) for row in value):
        raise EvidenceGap("INVALID_" + key.upper())
    return value


@dataclass
class Investigation:
    case_id: str
    gateway: ResilientGateway
    trace: TraceWriter
    refs: list[str] = field(default_factory=list)
    evidence_entities: dict[str, set[str]] = field(default_factory=dict)
    entities: dict[str, list[str]] = field(
        default_factory=lambda: {
            "order_ids": [],
            "item_ids": [],
            "seller_ids": [],
            "payment_references": [],
            "shipment_ids": [],
        }
    )
    conflicts: list[dict[str, Any]] = field(default_factory=list)

    def emit(self, event_type: str, actor: str, **fields: Any) -> None:
        self.trace.emit(case_id=self.case_id, event_type=event_type, actor=actor, **fields)

    async def fetch(self, tool: str, **arguments: str) -> dict[str, Any]:
        actor, domain = TOOLS[tool]
        self.emit("task_assigned", "coordinator", target=actor, decision_code=tool.upper())
        try:
            envelope = await self.gateway.call(tool, case_id=self.case_id, **arguments)
        except GatewayError:
            self.emit("handoff", actor, target="coordinator", decision_code="SOURCE_UNAVAILABLE")
            raise
        data = envelope.get("data")
        scope_key, expected = next(iter(arguments.items()))
        if (
            envelope.get("domain") != domain
            or not isinstance(data, dict)
            or data.get(scope_key) != expected
        ):
            self.emit("handoff", actor, target="coordinator", decision_code="INVALID_SOURCE_SCOPE")
            raise EvidenceGap("INVALID_SOURCE_SCOPE")
        ref = envelope["evidence_ref"]
        if ref not in self.refs:
            self.refs.append(ref)
        self.emit("tool_result_consumed", actor, tool_name=tool, evidence_refs=[ref])
        decision = "ENTITY_NOT_FOUND" if data.get("found") is False else "EVIDENCE_READY"
        self.emit(
            "handoff", actor, target="coordinator", decision_code=decision, evidence_refs=[ref]
        )
        return data

    async def items(self, order_id: str) -> list[dict[str, Any]]:
        items = rows(await self.fetch("get_order_items", order_id=order_id), "items")
        self.entities["item_ids"] = unique_ids(item.get("item_id") for item in items)
        self.entities["seller_ids"] = unique_ids(item.get("seller_id") for item in items)
        self.record_entities("item_ids", "seller_ids")
        return items

    async def captures(self, order_id: str) -> list[dict[str, Any]]:
        payment = await self.fetch("get_payments", order_id=order_id)
        captures = [row for row in rows(payment, "payments") if row.get("status") == "captured"]
        self.entities["payment_references"] = unique_ids(
            row.get("payment_reference") for row in captures
        )
        self.record_entities("payment_references")
        return captures

    async def policy(self, topic: str) -> dict[str, Any]:
        return await self.fetch("get_policy", topic=topic)

    def record_entities(self, *fields: str) -> None:
        for name in fields:
            self.evidence_entities.setdefault(name, set()).update(self.entities[name])


@dataclass
class Decision:
    issue: str
    status: str
    cause: str
    party: str
    actions: list[str]
    lines: list[dict[str, Any]] = field(default_factory=list)
    party_ids: list[str] = field(default_factory=list)
    confidence: float = 0.98


def refund_line(reason: str, amount: Decimal, entity_id: str) -> dict[str, Any]:
    return {"reason_code": reason, "amount_brl": float(amount), "entity_id": entity_id}


def require_policy(policy: dict[str, Any], field_name: str, *terms: str) -> None:
    instruction = policy.get(field_name)
    if not isinstance(instruction, str) or not all(term in instruction.lower() for term in terms):
        raise EvidenceGap("POLICY_RULE_UNAVAILABLE")


async def investigate_refunds(
    investigation: Investigation, order_id: str, received_at: Any
) -> Decision | None:
    refund_data = await investigation.fetch("get_refunds", order_id=order_id)
    refunds = rows(refund_data, "refunds")
    if not refunds:
        return None
    failed = [row for row in refunds if row.get("status") == "failed"]
    pending = [row for row in refunds if row.get("status") == "pending"]
    completed = [
        row for row in refunds if row.get("status") in {"completed", "succeeded", "refunded"}
    ]
    refs = unique_ids(row.get("payment_reference") for row in refunds)
    investigation.entities["payment_references"] = refs
    investigation.record_entities("payment_references")
    if len(refunds) != 1:
        raise EvidenceGap("MULTIPLE_REFUNDS_REQUIRE_RECONCILIATION")
    if completed:
        return Decision(
            "unsupported_claim",
            "no_action",
            "REFUND_ALREADY_COMPLETED",
            "unknown",
            [],
            confidence=0.90,
        )
    policy = await investigation.policy("refund_sla")
    if failed:
        require_policy(policy, "failed_refund", "re-issue", "full refund amount")
        row = failed[0]
        refund_id = row.get("refund_id")
        if not refund_id or money(row.get("amount")) == ZERO:
            raise EvidenceGap("INCOMPLETE_FAILED_REFUND")
        line = refund_line("FAILED_REFUND", money(row["amount"]), refund_id)
        return Decision(
            "refund_failed",
            "action_required",
            "REFUND_FAILED",
            "payment_provider",
            ["REISSUE_REFUND"],
            [line],
        )
    if pending:
        require_policy(policy, "pending_within_sla", "no new refund", "expected date")
        received = timestamp(received_at)
        requested = timestamp(pending[0].get("requested_at"))
        expected = timestamp(pending[0].get("expected_by"))
        days = policy.get("processing_days")
        if expected is None and requested and isinstance(days, int) and 0 < days <= 365:
            expected = requested + timedelta(days=days)
        if received is None or expected is None or (requested and received < requested):
            raise EvidenceGap("INCOMPLETE_REFUND_TIMELINE")
        if received > expected:
            return Decision(
                "refund_pending",
                "action_required",
                "REFUND_SLA_EXCEEDED",
                "payment_provider",
                ["ESCALATE_REFUND"],
                confidence=0.90,
            )
        return Decision(
            "refund_pending",
            "no_action",
            "REFUND_PROCESSING",
            "payment_provider",
            ["INFORM_REFUND_TIMELINE"],
        )
    raise EvidenceGap("UNKNOWN_REFUND_STATUS")


async def investigate_closed_order(
    investigation: Investigation, order_id: str, status: str
) -> Decision:
    if status == "unavailable":
        await investigation.items(order_id)
        for seller_id in investigation.entities["seller_ids"]:
            await investigation.fetch("get_seller", seller_id=seller_id)
    captures = await investigation.captures(order_id)
    total = sum((money(row.get("payment_value")) for row in captures), ZERO)
    if total == ZERO:
        raise EvidenceGap("NO_CONFIRMED_CAPTURE")
    policy = await investigation.policy("refund")
    require_policy(policy, "canceled_or_unavailable_after_payment", "full amount captured")
    if policy.get("refund_line_entity") != "order_id":
        raise EvidenceGap("UNKNOWN_REFUND_ENTITY")
    cause = "ORDER_CANCELED" if status == "canceled" else "ORDER_UNAVAILABLE"
    sellers = investigation.entities["seller_ids"] if status == "unavailable" else []
    return Decision(
        f"{status}_order_paid",
        "action_required",
        cause,
        "seller" if sellers else "platform",
        ["ISSUE_REFUND"],
        [refund_line(cause, total, order_id)],
        sellers,
    )


async def investigate_payments(investigation: Investigation, order_id: str) -> Decision:
    captures = await investigation.captures(order_id)
    amounts = [money(row.get("payment_value")) for row in captures]
    total = sum(amounts, ZERO)
    keys: set[tuple[str, Decimal]] = set()
    duplicates: list[dict[str, Any]] = []
    ordered = sorted(
        zip(captures, amounts, strict=True),
        key=lambda pair: (
            str(pair[0].get("captured_at") or ""),
            str(pair[0].get("payment_sequential") or "").zfill(10),
        ),
    )
    for row, amount in ordered:
        authorization = row.get("authorization_id")
        if not isinstance(authorization, str) or not authorization or amount == ZERO:
            continue
        key = (authorization, amount)
        if key in keys:
            payment_ref = row.get("payment_reference")
            if not payment_ref:
                raise EvidenceGap("MISSING_DUPLICATE_PAYMENT_REFERENCE")
            duplicates.append(refund_line("DUPLICATE_CAPTURE", amount, payment_ref))
        keys.add(key)
    if duplicates:
        policy = await investigation.policy("payments")
        require_policy(policy, "duplicate_capture", "same authorization_id", "refund the duplicate")
        return Decision(
            "duplicate_charge",
            "action_required",
            "DUPLICATE_CAPTURE",
            "payment_provider",
            ["REFUND_DUPLICATE_CAPTURE"],
            duplicates,
        )
    items = await investigation.items(order_id)
    if not items or not captures:
        raise EvidenceGap("INCOMPLETE_PAYMENT_RECONCILIATION")
    expected = sum(
        (money(item.get("price")) + money(item.get("freight_value")) for item in items), ZERO
    )
    policy = await investigation.policy("payments")
    if total > expected:
        require_policy(policy, "overcharge", "refund the difference")
        return Decision(
            "payment_mismatch",
            "action_required",
            "PAYMENT_OVERCHARGE",
            "payment_provider",
            ["REFUND_OVERCHARGE"],
            [refund_line("OVERCHARGE", total - expected, order_id)],
        )
    if total == expected and len(captures) > 1:
        require_policy(policy, "split_payment", "captures are valid", "price plus freight")
        return Decision("valid_split_payment", "no_action", "VALID_SPLIT_PAYMENT", "unknown", [])
    if total == expected:
        return Decision("unsupported_claim", "no_action", "PAYMENT_RECONCILED", "unknown", [])
    raise EvidenceGap("CAPTURES_BELOW_ORDER_TOTAL")


async def investigate_shipment(
    investigation: Investigation, order_id: str, order: dict[str, Any], message: str
) -> Decision:
    shipment = await investigation.fetch("get_shipment", order_id=order_id)
    if shipment.get("found") is False:
        raise EvidenceGap("SHIPMENT_NOT_FOUND")
    investigation.entities["shipment_ids"] = unique_ids([shipment.get("shipment_id")])
    investigation.record_entities("shipment_ids")
    delivered = timestamp(shipment.get("delivered_at"))
    order_delivered = timestamp(order.get("order_delivered_customer_date"))
    if delivered and order_delivered and delivered != order_delivered:
        source_policy = await investigation.policy("data_sources")
        require_policy(source_policy, "delivery_date", "shipment", "authoritative")
        investigation.conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "PREFER_CARRIER_TRACKING",
            }
        )
    estimated = timestamp(order.get("order_estimated_delivery_date"))
    policy = await investigation.policy("late_delivery")
    if delivered is None or estimated is None:
        raise EvidenceGap("INCOMPLETE_DELIVERY_TIMELINE")
    require_policy(policy, "definition", "calendar day", "order_estimated_delivery_date")
    if re.search(r"\b(never received|did not receive|didn't receive|not received)\b", message):
        return Decision(
            "unsupported_claim", "no_action", "DELIVERY_CONFIRMED", "unknown", [], confidence=0.94
        )
    if delivered.date() <= estimated.date():
        return Decision("unsupported_claim", "no_action", "ON_TIME_DELIVERY", "unknown", [])
    items = await investigation.items(order_id)
    limits = [timestamp(item.get("shipping_limit_date")) for item in items]
    handed = timestamp(shipment.get("handed_to_carrier_at"))
    if not limits or any(limit is None for limit in limits) or handed is None:
        raise EvidenceGap("INCOMPLETE_HANDOFF_TIMELINE")
    require_policy(policy, "responsibility", "latest shipping_limit_date", "logistics provider")
    require_policy(policy, "compensation", "total freight_value")
    freight = sum((money(item.get("freight_value")) for item in items), ZERO)
    latest = max(limit for limit in limits if limit is not None)
    seller_late = handed > latest
    seller_ids = unique_ids(
        item.get("seller_id") for item, limit in zip(items, limits, strict=True) if limit == latest
    )
    carrier_ids = unique_ids([shipment.get("carrier_id")])
    cause = "SELLER_LATE_HANDOFF" if seller_late else "LOGISTICS_DELAY"
    lines = [refund_line("LATE_DELIVERY_FREIGHT", freight, order_id)] if freight else []
    return Decision(
        "late_delivery_seller" if seller_late else "late_delivery_logistics",
        "action_required",
        cause,
        "seller" if seller_late else "logistics_provider",
        ["REFUND_SHIPPING"] if lines else ["REVIEW_DELIVERY_DELAY"],
        lines,
        seller_ids if seller_late else carrier_ids,
    )


async def decide(investigation: Investigation, case: dict[str, Any]) -> Decision:
    candidates = unique_ids(case.get("referenced_order_ids") or [])
    if not candidates:
        raise EvidenceGap("NO_ORDER_REFERENCE")
    found = []
    for order_id in candidates:
        order = await investigation.fetch("get_order", order_id=order_id)
        if order.get("found") is not False:
            found.append(order)
    if not found:
        raise EvidenceGap("ORDER_NOT_FOUND")
    if len(found) != 1:
        raise EvidenceGap("AMBIGUOUS_ORDER")
    order = found[0]
    order_id = order["order_id"]
    investigation.entities["order_ids"] = [order_id]
    investigation.record_entities("order_ids")
    status = order.get("order_status")
    message = str(case.get("customer_message", "")).lower()
    if "refund" in message and REFUND_STATUS_CLAIM.search(message):
        refund = await investigate_refunds(investigation, order_id, case.get("received_at"))
        if refund is not None:
            return refund
    if status in {"canceled", "unavailable"}:
        return await investigate_closed_order(investigation, order_id, status)
    if SHIPPING_CLAIM.search(message):
        return await investigate_shipment(investigation, order_id, order, message)
    if re.search(r"\b(paid|payment|pay|charge\w*|amount taken|money|card)\b", message):
        return await investigate_payments(investigation, order_id)
    raise EvidenceGap("UNRESOLVED_COMPLAINT")


def build_output(investigation: Investigation, decision: Decision) -> dict[str, Any]:
    total = sum((money(line["amount_brl"]) for line in decision.lines), ZERO)
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": investigation.case_id,
        "assessment": {
            "primary_issue": decision.issue,
            "case_status": decision.status,
            "confidence": decision.confidence,
        },
        "affected_entities": investigation.entities,
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": decision.cause, "rank": 1}],
            "responsible_parties": [
                {"party_type": decision.party, "party_id": party_id}
                for party_id in (decision.party_ids[:5] or [None])
            ],
        },
        "evidence_refs": investigation.refs,
        "data_conflicts": investigation.conflicts,
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": float(total),
            "refund_lines": decision.lines,
        },
        "resolution_actions": decision.actions,
    }


def verify(investigation: Investigation, output: dict[str, Any]) -> None:
    investigation.trace.contracts.validate_output(output, "draft case output")
    assessment = output["assessment"]
    financial = output["financial_resolution"]
    refund = money(financial["recommended_refund_brl"])
    total = sum((money(line["amount_brl"]) for line in financial["refund_lines"]), ZERO)
    if total != refund:
        raise EvidenceGap("REFUND_TOTAL_MISMATCH")
    if assessment["case_status"] == "no_action" and refund != ZERO:
        raise EvidenceGap("REFUND_STATUS_MISMATCH")
    if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        raise EvidenceGap("MISSING_RESOLUTION_ACTION")
    if set(output["evidence_refs"]) != set(investigation.refs) or any(
        not set(values).issubset(investigation.evidence_entities.get(name, set()))
        for name, values in output["affected_entities"].items()
    ):
        raise EvidenceGap("EVIDENCE_SCOPE_MISMATCH")
    if not output["evidence_refs"] or assessment["confidence"] < 0.5:
        raise EvidenceGap("UNSUPPORTED_DECISION")
    for party in output["root_cause_analysis"]["responsible_parties"]:
        if (
            party["party_type"] == "seller"
            and party["party_id"] not in (investigation.entities["seller_ids"])
        ):
            raise EvidenceGap("SELLER_SCOPE_MISMATCH")


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    investigation = Investigation(case["case_id"], gateway, trace)
    try:
        decision = await decide(investigation, case)
        investigation.emit(
            "task_assigned", "coordinator", target="verifier", decision_code="CHECK_DECISION"
        )
        output = build_output(investigation, decision)
        verify(investigation, output)
        verification = "PASS"
    except (EvidenceGap, ContractError) as exc:
        verification = str(exc) if isinstance(exc, EvidenceGap) else "INVALID_DRAFT_SCHEMA"
        output = insufficient_evidence_output(
            investigation.case_id, reason=verification, evidence_refs=investigation.refs
        )
        output["affected_entities"] = investigation.entities
        output["data_conflicts"] = investigation.conflicts
        trace.contracts.validate_output(output, "downgraded case output")
    investigation.emit(
        "verification_completed",
        "verifier",
        decision_code=verification,
        evidence_refs=output["evidence_refs"],
    )
    return output
