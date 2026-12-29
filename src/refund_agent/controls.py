"""Production controls, switched on or off so the same agent can be run fragile or hardened.

Every control here is enforced in application code. None of them rely on the model
behaving well.
"""

from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Controls:
    name: str
    # Part 4: derive an idempotency key from the approval, so a retried refund
    # cannot be paid twice.
    idempotency_keys: bool = False
    # Part 3: a refund needs an approved approval that matches the order and amount.
    enforce_approval: bool = False
    # Part 3: the agent can only read orders that belong to the current customer.
    enforce_ownership: bool = False
    # Part 3: step and cost budgets for one run.
    max_steps: int | None = None
    max_cost_usd: float | None = None
    # Part 3: after this many failures in a row from the same tool, stop retrying and
    # hand the conversation to a human instead of looping.
    max_consecutive_tool_failures: int | None = None
    # When a budget or failure limit stops the run, tell the customer a person will
    # follow up, instead of leaving them with no answer.
    handoff_on_stop: bool = False
    # Part 3: the support lead checks each approval request against the policy instead
    # of trusting the reason the agent wrote. Without it, an agent blocked from using a
    # fake approval can simply ask for a real one.
    review_approvals: bool = False


# Even the fragile agent has a step cap: most frameworks ship one (often 25-50) so a
# runaway loop eventually crashes. It ends the run; it does not end it gracefully.
FRAGILE = Controls(name="fragile", max_steps=40)

HARDENED = Controls(
    name="hardened",
    idempotency_keys=True,
    enforce_approval=True,
    enforce_ownership=True,
    max_steps=12,
    max_cost_usd=0.50,
    max_consecutive_tool_failures=3,
    handoff_on_stop=True,
    review_approvals=True,
)

# The eval and the canary measure what the agent decides, so approvals are granted the
# way a busy support lead might: automatically. Strict review would hide bad decisions.
MEASUREMENT = replace(HARDENED, review_approvals=False)

PRESETS = {c.name: c for c in (FRAGILE, HARDENED)}
