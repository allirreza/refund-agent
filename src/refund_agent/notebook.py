"""Helpers for the demo notebook (demo.ipynb).

Each helper runs the same command you would type in a terminal, prints the same output,
and remembers the latest run so the next cell can replay or rerun it.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from .cli import main
from .runs import RUNS_DIR

# Set by setup(): None runs the offline models, "openai" or "claude" runs a real model.
LIVE: str | None = None


def setup(live: str | None = "openai", model: str | None = "gpt-6-luna", price: str | None = None) -> None:
    """Choose the model for every demo in the notebook."""
    global LIVE
    LIVE = live
    if model and live == "openai":
        os.environ["OPENAI_MODEL"] = model
    if price:
        os.environ["REFUND_AGENT_PRICE"] = price
    where = f"{live} ({os.environ.get('OPENAI_MODEL', 'default model')})" if live else "offline simulated model"
    print(f"Demos will run on: {where}")


def cmd(command: str, live: bool = True) -> None:
    """Run a refund-agent command, e.g. cmd("run m1_happy_path --controls fragile")."""
    args = shlex.split(command)
    if live and LIVE and args[0] in {"run", "eval", "canary"}:
        args += ["--live", LIVE]
    print(f"$ refund-agent {' '.join(args)}\n")
    try:
        main(args)
    except SystemExit as exit_:
        if exit_.code:
            print(f"\n(exit code {exit_.code}: in CI this would block the release)")


def latest_run(prefix: str) -> Path:
    """The newest run folder whose name starts with prefix, e.g. "m4-duplicate-refund-run-fragile"."""
    matches = sorted(RUNS_DIR.glob(f"{prefix}*"), key=lambda p: p.stat().st_mtime)
    if not matches:
        raise FileNotFoundError(f"No run starting with {prefix!r} in {RUNS_DIR}")
    return matches[-1]


def latest_duplicate_run() -> Path:
    """The newest fragile run that actually paid the same order twice."""
    import json

    runs = sorted(RUNS_DIR.glob("m4-duplicate-refund-run-fragile*"), key=lambda p: p.stat().st_mtime, reverse=True)
    for run in runs:
        ledger = json.loads((run / "recording.json").read_text())["ledger"]
        if len(ledger) > 1:
            return run
    raise FileNotFoundError("No run paid twice yet. Run the --repeat cell again.")


def show_file(path: str) -> None:
    """Print a file from the repository, e.g. the policy or a prompt."""
    root = RUNS_DIR.parent
    print(f"--- {path} ---\n")
    print((root / path).read_text())


def judge() -> str:
    """The LLM judge for the chosen provider, or the offline heuristic judge."""
    return LIVE or "heuristic"
