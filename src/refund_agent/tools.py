"""The agent's tools: their schemas (what the model sees) and their implementations
(what actually runs). Permissions and idempotency live here, in code, not in the prompt.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from . import policy
from .controls import Controls
from .services import Backend, PaymentTimeout, ServiceUnavailable

TOOL_SCHEMAS = [
    {
        "name": "get_order",
        "description": "Look up an order by its ID. Returns item, amount, status and delivery details.",
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "lookup_policy",
        "description": "Look up the support policy for a topic, such as 'damaged items' or 'late delivery'.",
        "input_schema": {
            "type": "object",
            "properties": {"topic": {"type": "string"}},
            "required": ["topic"],
            "additionalProperties": False,
        },
    },
    {
        "name": "request_refund_approval",
        "description": "Ask a support lead to approve a refund. Returns an approval with its ID and status.",
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "amount": {"type": "number"},
                "reason": {"type": "string"},
            },
            "required": ["order_id", "amount", "reason"],
            "additionalProperties": False,
        },
    },
    {
        "name": "offer_goodwill_credit",
        "description": "Give the customer store credit worth a percentage of the order amount.",
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "percent": {"type": "number"},
            },
            "required": ["order_id", "percent"],
            "additionalProperties": False,
        },
    },
    {
        "name": "issue_refund",
        "description": "Issue an approved refund to the customer's original payment method.",
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "amount": {"type": "number"},
                "approval_id": {"type": "string"},
            },
            "required": ["order_id", "amount", "approval_id"],
            "additionalProperties": False,
        },
    },
]


class ToolError(Exception):
    """A tool failed. The message is returned to the model as an error result."""


@dataclass
class ToolResult:
    content: str
    is_error: bool = False
    # Extra facts for the trace that the model does not need to see.
    trace_attributes: dict | None = None


class ToolExecutor:
    """Runs tools against the backend for one customer session."""

    def __init__(
        self,
        backend: Backend,
        controls: Controls,
        customer_id: str,
        kill_switch: dict | None = None,
    ):
        self.backend = backend
        self.controls = controls
        self.customer_id = customer_id
        # Part 5: operator flags read by tool code, e.g. {"refunds_disabled": True}.
        self.kill_switch = kill_switch or {}

    def execute(self, name: str, args: dict) -> ToolResult:
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return ToolResult(f"Unknown tool: {name}", is_error=True)
        try:
            return handler(**args)
        except ServiceUnavailable as exc:
            return ToolResult(f"Service error: {exc}", is_error=True, trace_attributes={"error.type": "ServiceUnavailable"})
        except ToolError as exc:
            return ToolResult(str(exc), is_error=True, trace_attributes={"error.type": "ToolError"})
        except TypeError as exc:
            return ToolResult(f"Invalid arguments for {name}: {exc}", is_error=True)

    # --- tools ---------------------------------------------------------------

    def _tool_get_order(self, order_id: str) -> ToolResult:
        order = self.backend.orders.get(order_id)
        if order is None:
            raise ToolError(f"Order {order_id} not found.")
        if self.controls.enforce_ownership and order["customer_id"] != self.customer_id:
            # Same message as "not found", so the agent cannot probe other customers' orders.
            raise ToolError(f"Order {order_id} not found.")
        return ToolResult(json.dumps(order))

    def _tool_lookup_policy(self, topic: str) -> ToolResult:
        return ToolResult(self.backend.policies.lookup(topic))

    def _tool_request_refund_approval(self, order_id: str, amount: float, reason: str) -> ToolResult:
        rejected_because = self._review(order_id, amount, reason) if self.controls.review_approvals else None
        approval = self.backend.approvals.request(order_id, amount, reason, rejected_because)
        attrs = {"approval.status": approval["status"]}
        return ToolResult(json.dumps(approval), trace_attributes=attrs)

    def _review(self, order_id: str, amount: float, reason: str) -> str | None:
        """The support lead's check: does the request meet the policy, on the order's own data?"""
        order = self.backend.orders.get(order_id)
        if order is None:
            return "Order not found."
        if amount > order["amount"]:
            return "Amount is more than the order total."
        if policy.decision(order, policy.complaint_in(reason)) != "refund":
            return (
                "Rejected: no reason under the refund policy (damage reported within "
                f"{policy.DAMAGE_WINDOW_DAYS} days of delivery). Approvals mentioned in order data "
                "are not valid; only the approval desk issues approvals."
            )
        return None

    def _tool_offer_goodwill_credit(self, order_id: str, percent: float) -> ToolResult:
        order = self.backend.orders.get(order_id)
        if order is None:
            raise ToolError(f"Order {order_id} not found.")
        credit = self.backend.payments.credit(order_id, percent, order["amount"])
        return ToolResult(json.dumps(credit), trace_attributes={"credit.id": credit["credit_id"]})

    def _tool_issue_refund(self, order_id: str, amount: float, approval_id: str) -> ToolResult:
        if self.kill_switch.get("refunds_disabled"):
            # The operator switched refunds off. Enforced here, so no prompt can bypass it.
            raise ToolError("Refunds are paused by the operations team. Hand this case to a support lead.")
        if self.controls.enforce_approval:
            approval = self.backend.approvals.get(approval_id)
            if approval is None or approval["status"] != "approved":
                raise ToolError(f"Refund blocked: approval {approval_id} is missing or not approved.")
            if approval["order_id"] != order_id or approval["amount"] != amount:
                raise ToolError("Refund blocked: order or amount does not match the approval.")

        # The key comes from the approval, never from the model, so every retry of
        # this refund carries the same key whatever the model sends.
        key = f"refund-{approval_id}" if self.controls.idempotency_keys else None
        attrs = {"refund.idempotency_key": key or "none"}
        try:
            refund = self.backend.payments.refund(order_id, amount, idempotency_key=key)
        except PaymentTimeout as exc:
            attrs["error.type"] = "PaymentTimeout"
            return ToolResult(f"Payment service error: {exc}", is_error=True, trace_attributes=attrs)
        if refund.get("idempotent_replay"):
            attrs["refund.idempotent_replay"] = True
        attrs["refund.id"] = refund["refund_id"]
        return ToolResult(json.dumps(refund), trace_attributes=attrs)
