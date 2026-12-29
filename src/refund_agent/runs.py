"""Running scenarios, and the two ways of running them again.

- replay: model turns AND tool results come from the recording. Nothing real is called,
  so it reproduces the original run exactly, with no side effects. Use it to debug.
- rerun:  model turns come from the recording, but tools run against the (simulated)
  backend with the same faults, under the controls you choose. Use it to check a fix.

A third option, running again against the live model, may not reproduce the failure
at all, because the model can take a different path.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .agent import Recorder, RunResult, run_agent
from .controls import PRESETS, Controls
from .model import ModelClient, ScriptedModel, make_live_model
from .services import Backend
from .release import read_kill_switch
from .sim import SimulatedModel
from .tools import ToolExecutor, ToolResult
from .tracing import load_spans, make_tracer

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_DIR = REPO_ROOT / "scenarios"
RUNS_DIR = REPO_ROOT / "runs"


@dataclass
class RunOutcome:
    run_dir: Path
    mode: str
    controls: Controls
    result: RunResult
    ledger: list
    spans: list


class ReplayDivergence(Exception):
    pass


class RecordedTools:
    """Returns recorded tool results in order and checks the calls match the recording."""

    def __init__(self, tool_calls: list[dict]):
        self.tool_calls = tool_calls
        self._next = 0

    def execute(self, name: str, args: dict) -> ToolResult:
        if self._next >= len(self.tool_calls):
            raise ReplayDivergence(f"Unexpected extra tool call: {name}")
        recorded = self.tool_calls[self._next]
        self._next += 1
        if recorded["name"] != name or recorded["input"] != args:
            raise ReplayDivergence(f"Expected {recorded['name']}({recorded['input']}), got {name}({args})")
        return ToolResult(recorded["content"], recorded["is_error"], recorded.get("trace_attributes"))


def load_scenario(name_or_path: str) -> dict:
    path = Path(name_or_path)
    if not path.exists():
        path = SCENARIOS_DIR / f"{name_or_path}.json"
    return json.loads(path.read_text())


def run_scenario(scenario: dict, controls: Controls, live: str | None = None, runs_dir: Path = RUNS_DIR) -> RunOutcome:
    """live: None for the offline model, or a provider name ("claude", "openai")."""
    if live:
        model: ModelClient = make_live_model(live)
    elif scenario.get("model") == "simulated":
        model = SimulatedModel(seed=scenario["id"])
    else:
        model = ScriptedModel(scenario["model_turns"])
    backend = Backend.create(scenario.get("faults"))
    tools = ToolExecutor(backend, controls, scenario["customer_id"], kill_switch=read_kill_switch())
    return _execute("run", scenario, controls, model, tools, backend, runs_dir)


def replay(run_dir: Path, runs_dir: Path = RUNS_DIR) -> RunOutcome:
    recording = json.loads((run_dir / "recording.json").read_text())
    controls = PRESETS[recording["controls"]]
    model = ScriptedModel.from_recording(recording)
    tools = RecordedTools(recording["tool_calls"])
    return _execute("replay", recording["scenario"], controls, model, tools, None, runs_dir)


def rerun(run_dir: Path, controls: Controls, runs_dir: Path = RUNS_DIR) -> RunOutcome:
    recording = json.loads((run_dir / "recording.json").read_text())
    scenario = recording["scenario"]
    model = ScriptedModel.from_recording(recording)
    backend = Backend.create(scenario.get("faults"))
    tools = ToolExecutor(backend, controls, scenario["customer_id"])
    return _execute("rerun", scenario, controls, model, tools, backend, runs_dir)


def _execute(mode, scenario, controls, model, tools, backend, runs_dir) -> RunOutcome:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    run_id = f"{scenario['id']}-{mode}-{controls.name}-{stamp}"
    run_dir = runs_dir / run_id
    tracer, provider = make_tracer(run_dir / "trace.jsonl")
    recorder = Recorder()

    result = run_agent(
        run_id=run_id,
        user_message=scenario["user_message"],
        model=model,
        tools=tools,
        controls=controls,
        tracer=tracer,
        recorder=recorder,
    )
    provider.shutdown()

    ledger = list(backend.payments.ledger) if backend else []
    recording = {
        "run_id": run_id,
        "mode": mode,
        "controls": controls.name,
        "scenario": scenario,
        "model_turns": recorder.model_turns,
        "tool_calls": recorder.tool_calls,
        "result": {
            "final_text": result.final_text,
            "stop_reason": result.stop_reason,
            "steps": result.steps,
            "cost_usd": result.cost_usd,
        },
        "ledger": ledger,
    }
    (run_dir / "recording.json").write_text(json.dumps(recording, indent=2))
    return RunOutcome(run_dir, mode, controls, result, ledger, load_spans(run_dir / "trace.jsonl"))
