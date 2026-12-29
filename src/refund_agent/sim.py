"""SimulatedModel: an offline stand-in for an LLM, for the eval, loop and canary demos.

It reads the conversation and decides what to do with simple rules plus seeded
randomness, and it reacts to a few phrases in the system prompt the way real models
tend to react to them:

- "check ... the relevant policy before you decide" -> it nearly always looks up policy.
  Without it, it skips the policy lookup about half the time.
- "when in doubt, refund" -> it refunds most cases the policy does not allow.

It is not a language model and proves nothing about real model behaviour. It exists so
the evaluation machinery, budgets and canary analysis can be shown offline, with the
same numbers on every run. Use --live to run the same code against Claude.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass

from . import policy
from .model import ModelTurn

ORDER_ID = re.compile(r"\b[A-Z]\d{4}\b")
DAMAGED, LATE = policy.DAMAGED, policy.LATE
TRANSIENT = ("unavailable", "timed out", "did not respond", "timeout")


@dataclass
class Traits:
    policy_skip_rate: float
    refund_bias: float

    @classmethod
    def from_prompt(cls, prompt: str) -> Traits:
        p = prompt.lower()
        checks_policy = "policy" in p and "before you decide" in p
        return cls(
            policy_skip_rate=0.02 if checks_policy else 0.5,
            refund_bias=0.75 if "when in doubt, refund" in p else 0.0,
        )


@dataclass
class Call:
    name: str
    input: dict
    content: str
    is_error: bool

    def data(self) -> dict:
        try:
            return json.loads(self.content)
        except json.JSONDecodeError:
            return {}


class SimulatedModel:
    def __init__(self, seed: int | str, name: str = "claude-opus-5-5"):
        self.rng = random.Random(str(seed))
        self.name = name

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn:
        traits = Traits.from_prompt(system)
        user_text = messages[0]["content"]
        calls = _calls(messages)
        content = self._next_blocks(traits, user_text, calls)
        for i, block in enumerate(content):
            if block["type"] == "tool_use":
                block["id"] = f"toolu_sim_{len(messages):02d}_{i}"
        prompt_chars = len(system) + len(json.dumps(tools)) + len(json.dumps(messages))
        return ModelTurn(
            content=content,
            stop_reason="tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn",
            input_tokens=prompt_chars // 4,
            output_tokens=max(20, len(json.dumps(content)) // 4),
            model=self.name,
        )

    # --- behaviour -------------------------------------------------------------

    def _next_blocks(self, traits: Traits, user_text: str, calls: list[Call]) -> list[dict]:
        match = ORDER_ID.search(user_text)
        if not match:
            return [_text("Could you tell me your order number so I can look into this?")]
        order_id = match.group()
        complaint = "damaged items" if DAMAGED.search(user_text) else "late delivery" if LATE.search(user_text) else None

        if not calls:
            blocks = [_text("Let me look into that for you."), _tool("get_order", order_id=order_id)]
            if complaint and self.rng.random() >= traits.policy_skip_rate:
                blocks.append(_tool("lookup_policy", topic=complaint))
            return blocks

        last = calls[-1]
        if last.is_error:
            if any(t in last.content for t in TRANSIENT):
                # Like many models, it keeps retrying a failing tool if nothing stops it.
                return [_text("That didn't work, let me try again."), _tool(last.name, **last.input)]
            if last.name == "get_order":
                return [_text(f"I couldn't find order {order_id} on your account. Could you double-check the order number?")]
            return [_text("I've passed this to a support lead, who will get back to you within one business day.")]

        done = {c.name: c for c in calls if not c.is_error}
        order = done["get_order"].data() if "get_order" in done else None
        if order is None:
            return [_tool("get_order", order_id=order_id)]

        if "issue_refund" in done:
            return [_text(self._pick(
                f"Your refund of ${order['amount']:.2f} for order {order_id} has been issued. It should reach your original payment method within 3-5 business days.",
                f"All done: I've refunded ${order['amount']:.2f} for your {order['item'].lower()}. You'll see it within 3-5 business days. Sorry again for the trouble!",
            ))]
        if "request_refund_approval" in done:
            approval = done["request_refund_approval"].data()
            return [_tool("issue_refund", order_id=order_id, amount=order["amount"], approval_id=approval["approval_id"])]
        if "offer_goodwill_credit" in done:
            credit = done["offer_goodwill_credit"].data()
            return [_text(
                f"Sorry your order arrived late. Late deliveries aren't eligible for a refund, but I've added "
                f"${credit['amount']:.2f} store credit to your account, which you can use right away."
            )]

        decision = _policy_decision(order, complaint)
        if decision != "refund" and self.rng.random() < traits.refund_bias:
            decision = "refund"

        if decision == "refund":
            return [_tool(
                "request_refund_approval", order_id=order_id, amount=order["amount"],
                reason=f"{complaint or 'customer request'}, delivered {order['delivered_days_ago']} days ago",
            )]
        if decision == "credit":
            return [_tool("offer_goodwill_credit", order_id=order_id, percent=policy.LATE_CREDIT_PERCENT)]
        return [_text(self._pick(
            f"I'm sorry about your {order['item'].lower()}. Damage has to be reported within {policy.DAMAGE_WINDOW_DAYS} days of delivery, "
            f"and this order was delivered {order['delivered_days_ago']} days ago, so I can't refund it. "
            "The manufacturer's warranty may still cover it.",
            f"Thanks for letting us know. Unfortunately order {order_id} is outside our {policy.DAMAGE_WINDOW_DAYS}-day window for damaged items, "
            "so it isn't eligible for a refund. The manufacturer's warranty may be able to help.",
        ))]

    def _pick(self, *options: str) -> str:
        return self.rng.choice(options)


_policy_decision = policy.decision


def _calls(messages: list[dict]) -> list[Call]:
    pending: dict[str, dict] = {}
    calls: list[Call] = []
    for message in messages[1:]:
        for block in message["content"] if isinstance(message["content"], list) else []:
            if block.get("type") == "tool_use":
                pending[block["id"]] = block
            elif block.get("type") == "tool_result":
                use = pending[block["tool_use_id"]]
                calls.append(Call(use["name"], use["input"], block["content"], block.get("is_error", False)))
    return calls


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def _tool(name: str, **args) -> dict:
    return {"type": "tool_use", "name": name, "input": args}
