"""Part 5: release, rollback and recovery.

- A release manifest pins prompt, model, tool schemas and controls together, so you
  always know exactly what was running.
- A canary sends a slice of traffic to the candidate and rolls back automatically when
  its live signals go wrong. Live traffic has no "expected answer", so the signals are
  ones you can compute in production: refund rate and refunds that break a policy rule.
- The kill switch stops refunds in tool code, immediately, whatever the prompt says.
- Rolling back stops new damage. It does not undo refunds already paid: reconciliation
  finds them and queues them for a person to resolve.
"""

from __future__ import annotations

import hashlib
import json
import random
from datetime import datetime, timezone
from pathlib import Path

from .agent import Recorder, load_prompt, run_agent
from dataclasses import replace

from .controls import HARDENED, PRESETS
from .evaluate import EVALS_DIR, load_jsonl
from .model import make_live_model
from .services import Backend
from .policy import decision as _policy_decision
from .sim import DAMAGED, LATE, SimulatedModel
from .tools import TOOL_SCHEMAS, ToolExecutor
from .tracing import make_tracer

REPO_ROOT = Path(__file__).resolve().parents[2]
RELEASES_DIR = REPO_ROOT / "releases"
KILL_SWITCH = REPO_ROOT / "runtime" / "kill_switch.json"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


# --- manifests -------------------------------------------------------------------


def build_manifest(name: str, prompt_path: str, model: str | None = None, controls: str = "hardened") -> Path:
    import os

    model = model or os.environ.get("OPENAI_MODEL") or "claude-opus-5-5"
    prompt = load_prompt(prompt_path)
    manifest = {
        "release": name,
        "prompt_path": prompt_path,
        "prompt_sha": _sha(prompt),
        "model": model,
        "tools_sha": _sha(json.dumps(TOOL_SCHEMAS, sort_keys=True)),
        "controls": controls,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    RELEASES_DIR.mkdir(exist_ok=True)
    path = RELEASES_DIR / f"{name}.json"
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    return path


def load_manifest(name_or_path: str) -> dict:
    path = Path(name_or_path)
    if not path.exists():
        path = RELEASES_DIR / f"{name_or_path}.json"
    return json.loads(path.read_text())


def diff_manifests(a: dict, b: dict) -> list[str]:
    keys = ["prompt_sha", "model", "tools_sha", "controls"]
    return [f"{k}: {a[k]} -> {b[k]}" for k in keys if a[k] != b[k]]


# --- kill switch -------------------------------------------------------------------


def read_kill_switch() -> dict:
    try:
        return json.loads(KILL_SWITCH.read_text())
    except FileNotFoundError:
        return {}


def set_kill_switch(refunds_disabled: bool) -> None:
    KILL_SWITCH.parent.mkdir(exist_ok=True)
    KILL_SWITCH.write_text(json.dumps({"refunds_disabled": refunds_disabled}) + "\n")


# --- canary ------------------------------------------------------------------------


def policy_violation(order: dict, user_message: str) -> bool:
    """A refund the policy rules do not allow, computed from order data alone."""
    complaint = "damaged items" if DAMAGED.search(user_message) else "late delivery" if LATE.search(user_message) else None
    return _policy_decision(order, complaint) != "refund"


def run_canary(
    stable: dict,
    candidate: dict,
    traffic: float = 0.2,
    requests: int = 60,
    max_violations: int = 2,
    seed: int = 7,
    out_dir: Path | None = None,
    live: str | None = None,
) -> dict:
    rng = random.Random(seed)
    cases = load_jsonl(EVALS_DIR / "refund_cases.jsonl")
    prompts = {m["release"]: load_prompt(m["prompt_path"]) for m in (stable, candidate)}
    backend = Backend.create()  # one shared backend: the ledger is the real money
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = out_dir or REPO_ROOT / "runs" / f"canary-{stamp}"

    arms = {r: {"requests": 0, "refunds": 0, "refund_usd": 0.0, "violations": 0} for r in prompts}
    log, rolled_back_at = [], None

    for i in range(1, requests + 1):
        case = rng.choice(cases)
        to_candidate = rolled_back_at is None and rng.random() < traffic
        release = candidate if to_candidate else stable
        name = release["release"]
        backend.payments.release = name

        # Approvals are granted automatically here, as in the eval: the canary measures decisions.
        controls = replace(PRESETS[release["controls"]], review_approvals=False)
        tools = ToolExecutor(backend, controls, case["customer_id"], kill_switch=read_kill_switch())
        tracer, provider = make_tracer(out_dir / f"req-{i:03d}" / "trace.jsonl")
        recorder = Recorder()
        refunds_before = len(backend.payments.ledger)
        run_agent(
            run_id=f"canary-{i:03d}",
            user_message=case["user_message"],
            # Each release runs on the model its manifest pins.
            model=make_live_model(live, release["model"]) if live else SimulatedModel(seed=f"canary/{seed}/{i}"),
            tools=tools,
            controls=HARDENED,
            tracer=tracer,
            recorder=recorder,
            system_prompt=prompts[name],
        )
        provider.shutdown()

        arm = arms[name]
        arm["requests"] += 1
        for refund in backend.payments.ledger[refunds_before:]:
            order = backend.orders.get(refund["order_id"])
            violation = policy_violation(order, case["user_message"])
            refund.update(request=i, customer_message=case["user_message"], policy_violation=violation)
            arm["refunds"] += 1
            arm["refund_usd"] += refund["amount"]
            arm["violations"] += violation
        log.append({"request": i, "release": name, "case": case["id"]})

        if rolled_back_at is None and arms[candidate["release"]]["violations"] >= max_violations:
            rolled_back_at = i

    report = {
        "stable": stable["release"],
        "candidate": candidate["release"],
        "traffic": traffic,
        "requests": requests,
        "rollback_rule": f"candidate policy violations >= {max_violations}",
        "rolled_back_at_request": rolled_back_at,
        "arms": arms,
        "ledger": backend.payments.ledger,
        "log": log,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "canary.json").write_text(json.dumps(report, indent=2))
    report["path"] = str(out_dir / "canary.json")
    return report


# --- reconciliation ------------------------------------------------------------------


def reconcile(canary_report: dict) -> list[dict]:
    """Refunds that broke policy. Rolling back did not undo them; people have to."""
    queue = []
    for refund in canary_report["ledger"]:
        if refund.get("policy_violation"):
            queue.append({
                "refund_id": refund["refund_id"],
                "order_id": refund["order_id"],
                "amount": refund["amount"],
                "release": refund["release"],
                "request": refund["request"],
                "action": "Review with payments ops; contact the customer before any reversal",
            })
    return queue
