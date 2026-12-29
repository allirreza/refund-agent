"""The OpenAI adapter translates messages both ways. Checked with a fake client, no key needed."""

from types import SimpleNamespace as NS

from refund_agent.controls import HARDENED
from refund_agent.model import OpenAIModel, _to_openai_input
from refund_agent.runs import load_scenario, run_scenario


def test_messages_translate_to_responses_input():
    messages = [
        {"role": "user", "content": "refund A1001"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "Checking."},
            {"type": "tool_use", "id": "c1", "name": "get_order", "input": {"order_id": "A1001"}},
        ]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "down", "is_error": True}]},
    ]
    assert _to_openai_input(messages) == [
        {"role": "user", "content": "refund A1001"},
        {"role": "assistant", "content": "Checking."},
        {"type": "function_call", "call_id": "c1", "name": "get_order", "arguments": '{"order_id": "A1001"}'},
        {"type": "function_call_output", "call_id": "c1", "output": "ERROR: down"},
    ]


class FakeResponses:
    """Answers like the API: first a tool call, then a final reply."""

    def __init__(self):
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        assert kwargs["instructions"] and kwargs["tools"][0]["type"] == "function"
        if self.calls == 1:
            output = [
                NS(type="reasoning"),
                NS(type="function_call", call_id="call_1", name="get_order", arguments='{"order_id": "A1001"}'),
            ]
        else:
            output = [NS(type="message", content=[NS(type="output_text", text="Your order is on its way.")])]
        return NS(output=output, usage=NS(input_tokens=100, output_tokens=10), model="gpt-test")


def test_agent_runs_end_to_end_on_openai_adapter(tmp_path, monkeypatch):
    model = OpenAIModel.__new__(OpenAIModel)
    model.name = "gpt-test"
    model.client = NS(responses=FakeResponses())
    monkeypatch.setattr("refund_agent.runs.make_live_model", lambda provider: model)

    outcome = run_scenario(load_scenario("m1_happy_path"), HARDENED, live="openai", runs_dir=tmp_path)
    assert outcome.result.final_text == "Your order is on its way."
    assert [s["name"] for s in outcome.spans if "execute_tool" in s["name"]] == ["execute_tool get_order"]
