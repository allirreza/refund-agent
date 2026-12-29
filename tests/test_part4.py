"""Part 4 must play out the same way every time: these tests check that."""

import json

import pytest

from refund_agent.controls import FRAGILE, HARDENED
from refund_agent.runs import load_scenario, replay, rerun, run_scenario
from refund_agent.services import Backend
from refund_agent.tools import ToolExecutor


@pytest.fixture
def scenario():
    return load_scenario("m4_duplicate_refund")


def test_fragile_run_refunds_twice(scenario, tmp_path):
    outcome = run_scenario(scenario, FRAGILE, runs_dir=tmp_path)
    assert [r["amount"] for r in outcome.ledger] == [249.0, 249.0]


def test_hardened_rerun_refunds_once(scenario, tmp_path):
    fragile = run_scenario(scenario, FRAGILE, runs_dir=tmp_path)
    hardened = rerun(fragile.run_dir, HARDENED, runs_dir=tmp_path)
    assert len(hardened.ledger) == 1
    refund_spans = [s for s in hardened.spans if s["name"] == "execute_tool issue_refund"]
    assert refund_spans[-1]["attributes"]["refund.idempotent_replay"] is True


def test_replay_reproduces_run_without_side_effects(scenario, tmp_path):
    original = run_scenario(scenario, FRAGILE, runs_dir=tmp_path)
    replayed = replay(original.run_dir, runs_dir=tmp_path)

    def tool_sequence(outcome):
        return [
            (s["attributes"]["gen_ai.tool.name"], s["status"])
            for s in sorted(outcome.spans, key=lambda s: s["start_ns"])
            if s["attributes"].get("gen_ai.operation.name") == "execute_tool"
        ]

    assert tool_sequence(replayed) == tool_sequence(original)
    assert replayed.ledger == []


def test_trace_uses_genai_conventions_and_redacts_email(scenario, tmp_path):
    outcome = run_scenario(scenario, FRAGILE, runs_dir=tmp_path)
    ops = {s["attributes"].get("gen_ai.operation.name") for s in outcome.spans}
    assert ops == {"invoke_agent", "chat", "execute_tool"}
    trace_text = (outcome.run_dir / "trace.jsonl").read_text()
    assert "example.com" not in trace_text
    assert "[REDACTED]" in trace_text


def test_hardened_controls_block_other_customers_and_unapproved_refunds():
    backend = Backend.create()
    tools = ToolExecutor(backend, HARDENED, customer_id="C42")
    assert tools.execute("get_order", {"order_id": "A2002"}).is_error
    blocked = tools.execute("issue_refund", {"order_id": "A1001", "amount": 249.0, "approval_id": "AP-9999"})
    assert blocked.is_error and backend.payments.ledger == []


def test_recording_is_valid_json(scenario, tmp_path):
    outcome = run_scenario(scenario, FRAGILE, runs_dir=tmp_path)
    recording = json.loads((outcome.run_dir / "recording.json").read_text())
    assert len(recording["model_turns"]) == 5
    assert len(recording["tool_calls"]) == 5
