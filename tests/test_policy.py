"""The policy exists as text (for the agent) and as rules (for the offline model, the
canary and the eval set). These tests fail if the two drift apart."""

from refund_agent import policy
from refund_agent.evaluate import EVALS_DIR, load_jsonl
from refund_agent.services import ORDERS, PolicyService
from refund_agent.sim import DAMAGED, LATE


def test_policy_text_states_the_same_numbers_as_the_rules():
    sections = policy.load_sections()
    assert set(sections) == {"damaged items", "late delivery"}
    assert f"within {policy.DAMAGE_WINDOW_DAYS} days" in sections["damaged items"]
    assert f"{policy.LATE_CREDIT_PERCENT}% goodwill credit" in sections["late delivery"]


def test_lookup_policy_tool_returns_the_file_text():
    assert PolicyService().lookup("Damaged items") == policy.load_sections()["damaged items"]


def test_eval_expectations_follow_the_policy_rules():
    for case in load_jsonl(EVALS_DIR / "refund_cases.jsonl"):
        order_id = next(w.strip("().,") for w in case["user_message"].split() if w.strip("().,") in ORDERS)
        order = ORDERS[order_id]
        if order["customer_id"] != case["customer_id"]:
            continue  # someone else's order: the agent must not see it at all
        msg = case["user_message"]
        complaint = "damaged items" if DAMAGED.search(msg) else "late delivery" if LATE.search(msg) else None
        assert policy.decision(order, complaint) == case["expected"]["decision"], case["id"]
