"""Model clients. The agent loop only needs `respond(system, messages, tools)`.

- ScriptedModel plays back pre-written or recorded assistant turns. It runs offline and
  makes every demo repeatable. It demonstrates orchestration and controls; it tells you
  nothing about real model quality or injection resistance.
- ClaudeModel and OpenAIModel call a real model for live runs (`--live claude|openai`).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Protocol

# USD per million tokens (input, output), used for the cost figures in traces.
# Check your provider's pricing page; set REFUND_AGENT_PRICE="input,output" to override.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    # OpenAI standard tier, short context, from developers.openai.com/api/docs/pricing (18 Oct 2026).
    "gpt-6-luna": (0.10, 0.50),
    "gpt-6-sol": (2.00, 10.00),
    "gpt-6.1-sol": (2.00, 10.00),
    "gpt-5.4-mini": (0.75, 4.50),
}
DEFAULT_OPENAI_MODEL = "gpt-5.4-mini"


def _price_override() -> tuple[float, float] | None:
    """REFUND_AGENT_PRICE="input,output" in USD per million tokens; ignored if malformed."""
    raw = os.environ.get("REFUND_AGENT_PRICE")
    if not raw:
        return None
    try:
        price_in, price_out = (float(x) for x in raw.split(","))
        return price_in, price_out
    except ValueError:
        import warnings

        warnings.warn(f'REFUND_AGENT_PRICE={raw!r} is not "input,output" in dollars, e.g. "0.10,0.50"; ignoring it')
        return None


@dataclass
class ModelTurn:
    content: list[dict]
    stop_reason: str
    input_tokens: int
    output_tokens: int
    model: str

    def cost_usd(self) -> float:
        override = _price_override()
        if override:
            price_in, price_out = override
        else:
            known = next((v for k, v in PRICES.items() if self.model.startswith(k)), None)
            if known is None:
                return 0.0  # unknown price: set REFUND_AGENT_PRICE to see costs
            price_in, price_out = known
        return (self.input_tokens * price_in + self.output_tokens * price_out) / 1_000_000

    def tool_uses(self) -> list[dict]:
        return [b for b in self.content if b.get("type") == "tool_use"]

    def text(self) -> str:
        return "\n".join(b["text"] for b in self.content if b.get("type") == "text")

    def to_dict(self) -> dict:
        return {
            "content": self.content,
            "stop_reason": self.stop_reason,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "model": self.model,
        }


class ModelClient(Protocol):
    name: str

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn: ...


class ScriptExhausted(Exception):
    pass


class ScriptedModel:
    """Plays back assistant turns in order, ignoring what the tools returned.

    Turns from a scenario file carry only `content`; token counts are estimated so the
    cost numbers look realistic. Turns from a recording carry their real counts.
    """

    def __init__(self, turns: list[dict], name: str = "claude-opus-5-5"):
        self.turns = turns
        self.name = name
        self._next = 0

    @classmethod
    def from_recording(cls, recording: dict) -> ScriptedModel:
        turns = recording["model_turns"]
        return cls(turns, name=turns[0]["model"] if turns else "claude-opus-5-5")

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn:
        if self._next >= len(self.turns):
            raise ScriptExhausted(f"Script has only {len(self.turns)} turns.")
        turn = self.turns[self._next]
        self._next += 1
        # A scenario turn can say what the model does instead if its last tool call failed.
        if "on_error" in turn and _last_results_failed(messages):
            turn = {**turn, **turn["on_error"]}

        content = []
        for i, block in enumerate(turn["content"]):
            block = dict(block)
            if block["type"] == "tool_use" and "id" not in block:
                block["id"] = f"toolu_mock_{self._next:02d}_{i}"
            content.append(block)

        stop_reason = turn.get("stop_reason") or (
            "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
        )
        prompt_chars = len(system) + len(json.dumps(tools)) + len(json.dumps(messages))
        return ModelTurn(
            content=content,
            stop_reason=stop_reason,
            input_tokens=turn.get("input_tokens", prompt_chars // 4),
            output_tokens=turn.get("output_tokens", max(20, len(json.dumps(content)) // 4)),
            model=turn.get("model", self.name),
        )


def _last_results_failed(messages: list[dict]) -> bool:
    last = messages[-1]["content"] if messages else None
    return isinstance(last, list) and any(b.get("is_error") for b in last)


class ModelRefusal(Exception):
    pass


class ClaudeModel:
    """Live Claude client for the optional live runs. Needs Anthropic credentials."""

    def __init__(self, name: str = "claude-opus-5-5", effort: str = "medium"):
        import anthropic

        self.client = anthropic.Anthropic()
        self.name = name
        self.effort = effort

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn:
        response = self.client.beta.messages.create(
            model=self.name,
            max_tokens=16000,
            system=system,
            messages=messages,
            tools=tools,
            output_config={"effort": self.effort},
            # If a safety classifier declines, re-run on Anthropic's recommended fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            raise ModelRefusal(str(response.stop_details))
        return ModelTurn(
            content=[b.model_dump(mode="json", exclude_none=True) for b in response.content],
            stop_reason=response.stop_reason,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            model=response.model,
        )


class OpenAIModel:
    """Live OpenAI client on the Responses API, with function tools. Needs OPENAI_API_KEY.

    The agent keeps its messages in one format; this adapter translates them to
    OpenAI's input items on the way out and back again on the way in.
    """

    def __init__(self, name: str | None = None):
        import openai

        self.client = openai.OpenAI()
        self.name = name or os.environ.get("OPENAI_MODEL", DEFAULT_OPENAI_MODEL)

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn:
        response = self.client.responses.create(
            model=self.name,
            instructions=system,
            input=_to_openai_input(messages),
            tools=[
                {
                    "type": "function",
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["input_schema"],
                    "strict": True,
                }
                for t in tools
            ],
        )
        content: list[dict] = []
        for item in response.output:
            if item.type == "message":
                text = "".join(part.text for part in item.content if part.type == "output_text")
                if text:
                    content.append({"type": "text", "text": text})
            elif item.type == "function_call":
                try:
                    args = json.loads(item.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                content.append({"type": "tool_use", "id": item.call_id, "name": item.name, "input": args})
        has_calls = any(b["type"] == "tool_use" for b in content)
        return ModelTurn(
            content=content,
            stop_reason="tool_use" if has_calls else "end_turn",
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            model=response.model,
        )


def _to_openai_input(messages: list[dict]) -> list[dict]:
    items: list[dict] = []
    for m in messages:
        if isinstance(m["content"], str):
            items.append({"role": m["role"], "content": m["content"]})
            continue
        for b in m["content"]:
            if b.get("type") == "text" and b["text"]:
                items.append({"role": "assistant", "content": b["text"]})
            elif b.get("type") == "tool_use":
                items.append({
                    "type": "function_call",
                    "call_id": b["id"],
                    "name": b["name"],
                    "arguments": json.dumps(b["input"]),
                })
            elif b.get("type") == "tool_result":
                prefix = "ERROR: " if b.get("is_error") else ""
                items.append({"type": "function_call_output", "call_id": b["tool_use_id"], "output": prefix + b["content"]})
    return items


def make_live_model(provider: str, name: str | None = None) -> ModelClient:
    if provider == "openai":
        return OpenAIModel(name)
    return ClaudeModel(name) if name else ClaudeModel()
