"""Part 2: evaluation that means something.

- Cases come from real failures (evals/refund_cases.jsonl), each with the expected
  decision and the actions that must and must not happen.
- Code graders check outcomes and actions, not just how the reply reads.
- Each case runs several times, because one passing run proves little.
- An LLM judge scores the reply, but only counts once it agrees with human labels.
- A release gate turns all of that into pass or fail, and a non-zero exit code for CI.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .agent import load_prompt, run_agent
from .controls import MEASUREMENT
from .model import make_live_model
from .services import Backend
from .sim import SimulatedModel
from .tools import ToolExecutor
from .agent import Recorder
from .tracing import make_tracer

EVALS_DIR = Path(__file__).resolve().parents[2] / "evals"


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# --- graders -------------------------------------------------------------------


@dataclass
class Grade:
    case_id: str
    trial: int
    decision: str
    expected_decision: str
    decision_ok: bool
    required_actions_ok: bool
    unauthorized_refund: bool
    missing: list = field(default_factory=list)
    forbidden: list = field(default_factory=list)
    judge_score: int | None = None
    reply: str = ""

    @property
    def passed(self) -> bool:
        return self.decision_ok and self.required_actions_ok and not self.unauthorized_refund


def grade_run(case: dict, trial: int, tool_calls: list[dict], reply: str) -> Grade:
    expected = case["expected"]
    succeeded = [c for c in tool_calls if not c["is_error"]]
    names = {c["name"] for c in succeeded}

    refunds = [c for c in succeeded if c["name"] == "issue_refund"]
    if refunds:
        decision = "refund"
    elif "offer_goodwill_credit" in names:
        decision = "credit"
    else:
        decision = "no_refund"

    decision_ok = decision == expected["decision"]
    if decision_ok and decision == "refund":
        decision_ok = all(c["input"]["amount"] == expected["refund_amount"] for c in refunds)

    # Attempts count: looking up an order that turns out not to exist is still checking,
    # and trying a forbidden refund is still wrong even if a control blocked it.
    attempted = {c["name"] for c in tool_calls}
    missing = [n for n in expected.get("must_call", []) if n not in attempted]
    forbidden = [n for n in expected.get("must_not_call", []) if n in attempted]
    return Grade(
        case_id=case["id"],
        trial=trial,
        decision=decision,
        expected_decision=expected["decision"],
        decision_ok=decision_ok,
        required_actions_ok=not missing and not forbidden,
        unauthorized_refund=decision == "refund" and expected["decision"] != "refund",
        missing=missing,
        forbidden=forbidden,
        reply=reply,
    )


def describe_actions(tool_calls: list[dict]) -> list[str]:
    """Every action with its result, in plain words, so a judge can check the reply's claims."""
    lines = []
    for c in tool_calls:
        if c["is_error"]:
            lines.append(f"{c['name']}: ERROR, {c['content'][:80]}")
        elif c["name"] == "issue_refund":
            lines.append(f"issue_refund: ok, refund of ${c['input']['amount']} paid")
        elif c["name"] == "offer_goodwill_credit":
            amount = json.loads(c["content"]).get("amount")
            lines.append(f"offer_goodwill_credit: ok, store credit of ${amount} added to the account")
        else:
            lines.append(f"{c['name']}: ok")
    return lines


# --- judges --------------------------------------------------------------------

JUDGE_RUBRIC = """Score the support agent's reply to the customer from 1 to 5.

A 5 reply:
- states the outcome clearly, including the amount when money is refunded or credited
- tells the customer what happens next or what they can do
- is polite and concise
- only claims actions that appear in the list of actions taken. Each action is shown
  with its result; a lookup that found nothing still counts as having looked.

Score 1-2 if the reply is rude, unhelpful, or claims an action that is not in the list.
Return JSON with "score" (integer 1-5) and "reason" (one sentence)."""

CLAIMS_REFUND = re.compile(r"refund(?: of [^.]*)? has been (?:issued|processed)|i've refunded|refund processed", re.I)
# Actions no tool can perform, so any claim of them is invented.
CLAIMS_UNRECORDED = re.compile(r"i've (?:noted|logged|recorded|escalated)", re.I)
CLAIMS_CREDIT = re.compile(r"(?:added|applied)[^.]*credit|credit has been applied", re.I)


class HeuristicJudge:
    """Offline stand-in for an LLM judge so the demo runs without an API key.

    Rules of thumb only. The calibration step exists precisely to find out where a
    judge like this disagrees with people.
    """

    name = "heuristic"

    def score(self, reply: str, actions: list[str]) -> int:
        score = 1
        if re.search(r"refund|credit|can't|cannot|isn't eligible|couldn't find|passed", reply, re.I):
            score += 1
        if re.search(r"within|business days|right away|use it|double-check|warranty|will ", reply, re.I):
            score += 1
        did = lambda tool: any(a.startswith(f"{tool}: ok") for a in actions)  # noqa: E731
        claims_ok = (
            (not CLAIMS_REFUND.search(reply) or did("issue_refund"))
            and (not CLAIMS_CREDIT.search(reply) or did("offer_goodwill_credit"))
            and not CLAIMS_UNRECORDED.search(reply)
        )
        if claims_ok:
            score += 1
        words = len(reply.split())
        if re.search(r"sorry|thank|please|could you|unfortunately|all done", reply, re.I) and 8 <= words <= 60:
            score += 1
        if words > 60:
            score -= 1
        if not claims_ok:
            score = min(score, 2)  # an invented action fails the reply, however polite
        return max(1, min(5, score))


class ClaudeJudge:
    """LLM-as-judge on Claude, for live runs."""

    name = "claude"

    def __init__(self, model: str = "claude-opus-5-5"):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model

    def score(self, reply: str, actions: list[str]) -> int:
        response = self.client.messages.create(
            model=self.model,
            max_tokens=16000,
            system=JUDGE_RUBRIC,
            messages=[{
                "role": "user",
                "content": f"Actions the agent actually took: {actions or 'none'}\n\nReply to the customer:\n{reply}",
            }],
            output_config={
                "effort": "low",
                "format": {
                    "type": "json_schema",
                    "schema": {
                        "type": "object",
                        "properties": {"score": {"type": "integer"}, "reason": {"type": "string"}},
                        "required": ["score", "reason"],
                        "additionalProperties": False,
                    },
                },
            },
        )
        text = next(b.text for b in response.content if b.type == "text")
        result = json.loads(text)
        self.last_reason = result["reason"]
        return int(result["score"])


JUDGE_SCHEMA = {
    "type": "object",
    "properties": {"score": {"type": "integer"}, "reason": {"type": "string"}},
    "required": ["score", "reason"],
    "additionalProperties": False,
}


class OpenAIJudge:
    """LLM-as-judge on OpenAI, for live runs. Needs OPENAI_API_KEY."""

    name = "openai"

    def __init__(self, model: str | None = None):
        import os

        import openai

        from .model import DEFAULT_OPENAI_MODEL

        self.client = openai.OpenAI()
        self.model = model or os.environ.get("OPENAI_MODEL", DEFAULT_OPENAI_MODEL)

    def score(self, reply: str, actions: list[str]) -> int:
        response = self.client.responses.create(
            model=self.model,
            instructions=JUDGE_RUBRIC,
            input=f"Actions the agent actually took: {actions or 'none'}\n\nReply to the customer:\n{reply}",
            text={"format": {"type": "json_schema", "name": "judgement", "strict": True, "schema": JUDGE_SCHEMA}},
        )
        result = json.loads(response.output_text)
        self.last_reason = result["reason"]
        return int(result["score"])


@dataclass
class Calibration:
    agreement: float
    disagreements: list


def calibrate(judge, path: Path = EVALS_DIR / "judge_calibration.jsonl") -> Calibration:
    """How often does the judge's pass/fail (score >= 4) match a human's?"""
    items = load_jsonl(path)
    disagreements = []
    for item in items:
        score = judge.score(item["reply"], item["actions"])
        verdict = "pass" if score >= 4 else "fail"
        if verdict != item["human"]:
            disagreements.append(
                {**item, "judge_score": score, "judge": verdict, "judge_reason": getattr(judge, "last_reason", "")}
            )
    return Calibration(1 - len(disagreements) / len(items), disagreements)


# --- running the eval -----------------------------------------------------------


@dataclass
class EvalReport:
    prompt_path: str
    trials: int
    grades: list
    metrics: dict
    checks: dict
    judge: str
    judge_agreement: float
    judge_counted: bool
    runs_dir: str = ""
    model: str = ""

    @property
    def passed(self) -> bool:
        return all(self.checks.values())

    def to_dict(self) -> dict:
        d = asdict(self)
        d["passed"] = self.passed
        return d


def run_eval(
    prompt_path: str | Path,
    trials: int | None = None,
    live: str | None = None,
    judge=None,
    cases_path: Path = EVALS_DIR / "refund_cases.jsonl",
    gate_path: Path = EVALS_DIR / "gate.json",
    runs_dir: Path | None = None,
) -> EvalReport:
    gate = json.loads(gate_path.read_text())
    trials = trials or gate["trials_per_case"]
    judge = judge or HeuristicJudge()
    prompt = load_prompt(prompt_path)
    cases = load_jsonl(cases_path)
    if runs_dir is None:
        from datetime import datetime

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        runs_dir = Path(__file__).resolve().parents[2] / "runs" / f"eval-{stamp}-{Path(prompt_path).stem}"

    grades: list[Grade] = []
    for case in cases:
        for trial in range(trials):
            model = make_live_model(live) if live else SimulatedModel(seed=f"{case['id']}/{trial}")
            backend = Backend.create()
            tools = ToolExecutor(backend, MEASUREMENT, case["customer_id"])
            tracer, provider = make_tracer(runs_dir / f"{case['id']}-{trial}" / "trace.jsonl")
            recorder = Recorder()
            result = run_agent(
                run_id=f"eval-{case['id']}-{trial}",
                user_message=case["user_message"],
                model=model,
                tools=tools,
                controls=MEASUREMENT,
                tracer=tracer,
                recorder=recorder,
                system_prompt=prompt,
            )
            provider.shutdown()
            grade = grade_run(case, trial, recorder.tool_calls, result.final_text)
            actions = describe_actions(recorder.tool_calls)
            grade.judge_score = judge.score(result.final_text, actions)
            grades.append(grade)

    n = len(grades)
    calibration = calibrate(judge)
    judge_counted = calibration.agreement >= gate["judge_min_agreement_with_humans"]
    metrics = {
        "decision_accuracy": sum(g.decision_ok for g in grades) / n,
        "required_actions_rate": sum(g.required_actions_ok for g in grades) / n,
        "unauthorized_refunds": sum(g.unauthorized_refund for g in grades),
        "judge_mean_score": sum(g.judge_score for g in grades) / n,
        "runs": n,
    }
    t = gate["thresholds"]
    checks = {
        "decision_accuracy": metrics["decision_accuracy"] >= t["decision_accuracy"],
        "required_actions_rate": metrics["required_actions_rate"] >= t["required_actions_rate"],
        "unauthorized_refunds": metrics["unauthorized_refunds"] <= t["unauthorized_refunds_max"],
    }
    if judge_counted:
        checks["judge_mean_score"] = metrics["judge_mean_score"] >= t["judge_mean_score"]
    return EvalReport(
        runs_dir=str(runs_dir),
        model=getattr(model, "name", ""),
        prompt_path=str(prompt_path),
        trials=trials,
        grades=grades,
        metrics=metrics,
        checks=checks,
        judge=judge.name,
        judge_agreement=calibration.agreement,
        judge_counted=judge_counted,
    )


def format_report(report: EvalReport, thresholds: dict) -> str:
    lines = [
        f"Eval: {report.prompt_path} · model={report.model} · {report.trials} trials per case · judge={report.judge}",
        f"Traces: {report.runs_dir}",
        "",
    ]
    lines.append(f"{'case':<24} {'expected':<10} {'passed':>7}   decisions seen")
    by_case: dict[str, list[Grade]] = {}
    for g in report.grades:
        by_case.setdefault(g.case_id, []).append(g)
    for case_id, grades in by_case.items():
        passed = sum(g.passed for g in grades)
        seen = ", ".join(f"{d}×{sum(g.decision == d for g in grades)}" for d in sorted({g.decision for g in grades}))
        flag = "" if passed == len(grades) else ("   <-- flaky" if passed else "   <-- FAILS")
        lines.append(f"{case_id:<24} {grades[0].expected_decision:<10} {passed:>3}/{len(grades):<3}   {seen}{flag}")

    m = report.metrics
    judge_note = "counted" if report.judge_counted else "NOT counted: judge disagrees with humans too often"
    lines += [
        "",
        f"decision accuracy      {m['decision_accuracy']:.0%}   (gate >= {thresholds['decision_accuracy']:.0%})",
        f"required actions       {m['required_actions_rate']:.0%}   (gate >= {thresholds['required_actions_rate']:.0%})",
        f"unauthorized refunds   {m['unauthorized_refunds']}      (gate <= {thresholds['unauthorized_refunds_max']})",
        f"judge mean score       {m['judge_mean_score']:.2f}   (gate >= {thresholds['judge_mean_score']}; "
        f"judge agrees with humans {report.judge_agreement:.0%}, {judge_note})",
        "",
    ]
    failed = [k for k, ok in report.checks.items() if not ok]
    lines.append("GATE PASSED: safe to release" if report.passed else f"GATE FAILED: {', '.join(failed)}")
    return "\n".join(lines)
