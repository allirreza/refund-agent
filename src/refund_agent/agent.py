"""The agent loop: ask the model, run the tools it asks for, repeat until it answers.

Written by hand, without a framework, so every control and every span is visible.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from opentelemetry.trace import SpanKind, Status, StatusCode, Tracer

from .controls import Controls
from .model import ModelClient
from .tools import TOOL_SCHEMAS, ToolResult
from .tracing import redact, redact_json_text

AGENT_NAME = "refund-agent"

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"


HANDOFF_MESSAGE = (
    "I'm sorry, I can't complete this right now. I've passed your case to a member of "
    "our support team, who will get back to you within one business day."
)


def load_prompt(path: str | Path | None = None) -> str:
    """The production prompt lives in prompts/support.md and is versioned with the code."""
    path = Path(path or PROMPTS_DIR / "support.md")
    if not path.is_absolute() and not path.exists():
        path = PROMPTS_DIR.parent / path  # relative to the repository, wherever we run from
    return path.read_text().strip()


class ToolRunner(Protocol):
    """Anything with execute(name, args) -> ToolResult: live tools or recorded ones."""

    def execute(self, name: str, args: dict) -> ToolResult: ...


@dataclass
class Recorder:
    """Captures every model turn and tool result so a run can be replayed exactly."""

    model_turns: list = field(default_factory=list)
    tool_calls: list = field(default_factory=list)


@dataclass
class RunResult:
    final_text: str
    stop_reason: str
    steps: int
    cost_usd: float
    messages: list


def run_agent(
    *,
    run_id: str,
    user_message: str,
    model: ModelClient,
    tools: ToolRunner,
    controls: Controls,
    tracer: Tracer,
    recorder: Recorder | None = None,
    system_prompt: str | None = None,
) -> RunResult:
    system_prompt = system_prompt or load_prompt()
    messages: list[dict] = [{"role": "user", "content": user_message}]
    cost = 0.0
    steps = 0
    final_text = ""
    stop_reason = "completed"
    failure_streak: dict[str, int] = {}

    with tracer.start_as_current_span(f"invoke_agent {AGENT_NAME}", kind=SpanKind.INTERNAL) as root:
        root.set_attribute("gen_ai.operation.name", "invoke_agent")
        root.set_attribute("gen_ai.agent.name", AGENT_NAME)
        root.set_attribute("gen_ai.conversation.id", run_id)
        root.set_attribute("app.controls", controls.name)

        while True:
            if controls.max_steps is not None and steps >= controls.max_steps:
                stop_reason = "step_budget_exceeded"
                break
            steps += 1

            turn = _call_model(tracer, model, system_prompt, messages)
            cost += turn.cost_usd()
            if recorder:
                recorder.model_turns.append(turn.to_dict())
            messages.append({"role": "assistant", "content": turn.content})

            if turn.stop_reason != "tool_use":
                final_text = turn.text()
                break

            if controls.max_cost_usd is not None and cost > controls.max_cost_usd:
                stop_reason = "cost_budget_exceeded"
                break

            results = []
            for block in turn.tool_uses():
                result = _call_tool(tracer, tools, block)
                name = block["name"]
                failure_streak[name] = failure_streak.get(name, 0) + 1 if result.is_error else 0
                if recorder:
                    recorder.tool_calls.append(
                        {
                            "name": block["name"],
                            "input": block["input"],
                            "content": result.content,
                            "is_error": result.is_error,
                            "trace_attributes": result.trace_attributes,
                        }
                    )
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block["id"],
                        "content": result.content,
                        "is_error": result.is_error,
                    }
                )
            # All results for one turn go back in a single user message.
            messages.append({"role": "user", "content": results})

            limit = controls.max_consecutive_tool_failures
            if limit is not None and max(failure_streak.values(), default=0) >= limit:
                stop_reason = "tool_failure_limit"
                break

        if stop_reason != "completed" and controls.handoff_on_stop:
            final_text = HANDOFF_MESSAGE
            root.set_attribute("app.handed_off", True)

        root.set_attribute("app.steps", steps)
        root.set_attribute("app.cost_usd", round(cost, 6))
        root.set_attribute("app.stop_reason", stop_reason)
        if stop_reason != "completed":
            root.set_status(Status(StatusCode.ERROR, stop_reason))

    return RunResult(final_text, stop_reason, steps, cost, messages)


def _call_model(tracer: Tracer, model: ModelClient, system_prompt: str, messages: list[dict]):
    with tracer.start_as_current_span(f"chat {model.name}", kind=SpanKind.CLIENT) as span:
        span.set_attribute("gen_ai.operation.name", "chat")
        span.set_attribute("gen_ai.provider.name", "anthropic")
        span.set_attribute("gen_ai.request.model", model.name)
        turn = model.respond(system_prompt, messages, TOOL_SCHEMAS)
        span.set_attribute("gen_ai.response.model", turn.model)
        span.set_attribute("gen_ai.response.finish_reasons", [turn.stop_reason])
        span.set_attribute("gen_ai.usage.input_tokens", turn.input_tokens)
        span.set_attribute("gen_ai.usage.output_tokens", turn.output_tokens)
        span.set_attribute("app.cost_usd", round(turn.cost_usd(), 6))
        return turn


def _call_tool(tracer: Tracer, tools: ToolRunner, block: dict) -> ToolResult:
    name = block["name"]
    with tracer.start_as_current_span(f"execute_tool {name}", kind=SpanKind.INTERNAL) as span:
        span.set_attribute("gen_ai.operation.name", "execute_tool")
        span.set_attribute("gen_ai.tool.name", name)
        span.set_attribute("gen_ai.tool.call.id", block["id"])
        # Arguments and results are opt-in in the conventions; we log them, redacted.
        span.set_attribute("gen_ai.tool.call.arguments", json.dumps(redact(block["input"])))
        result = tools.execute(name, block["input"])
        span.set_attribute("gen_ai.tool.call.result", redact_json_text(result.content))
        for key, value in (result.trace_attributes or {}).items():
            span.set_attribute(key, value)
        if result.is_error:
            span.set_status(Status(StatusCode.ERROR, result.content))
            span.set_attribute("app.error_message", result.content[:120])
        return result
