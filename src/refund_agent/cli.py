"""Command line for the demos.

    refund-agent run m4_duplicate_refund --controls fragile
    refund-agent trace runs/<run-id>
    refund-agent replay runs/<run-id>
    refund-agent rerun runs/<run-id> --controls hardened
"""

from __future__ import annotations

import argparse
from pathlib import Path

from .controls import PRESETS
from .runs import RunOutcome, load_scenario, replay, rerun, run_scenario
from .tracing import format_trace, load_spans


LIVE_HELP = "Use a real model: claude (default) or openai"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="refund-agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run a scenario")
    p_run.add_argument("scenario", help="Scenario name in scenarios/ or a path to a JSON file")
    p_run.add_argument("--controls", choices=PRESETS, default="fragile")
    p_run.add_argument("--live", nargs="?", const="claude", choices=["claude", "openai"], help=LIVE_HELP)
    p_run.add_argument("--repeat", type=int, default=1, help="Run N times and summarise how often each outcome happened")

    p_trace = sub.add_parser("trace", help="Show the trace of a run")
    p_trace.add_argument("run_dir", type=Path)

    p_replay = sub.add_parser("replay", help="Reproduce a run exactly from its recording, without side effects")
    p_replay.add_argument("run_dir", type=Path)

    p_rerun = sub.add_parser("rerun", help="Replay recorded model turns against the backend under new controls")
    p_rerun.add_argument("run_dir", type=Path)
    p_rerun.add_argument("--controls", choices=PRESETS, default="hardened")

    p_eval = sub.add_parser("eval", help="Run the eval set against a prompt and apply the release gate")
    p_eval.add_argument("--prompt", default="prompts/support.md")
    p_eval.add_argument("--trials", type=int, help="Runs per case (default from evals/gate.json)")
    p_eval.add_argument("--live", nargs="?", const="claude", choices=["claude", "openai"], help=LIVE_HELP)
    p_eval.add_argument("--judge", choices=["heuristic", "claude", "openai"], default="heuristic")
    p_eval.add_argument("--report", type=Path, help="Write the full report as JSON")
    p_eval.add_argument("--cases", type=Path, help="Eval cases file (default: evals/refund_cases.jsonl)")
    p_eval.add_argument("--gate", type=Path, help="Gate thresholds file (default: evals/gate.json)")

    p_cal = sub.add_parser("calibrate-judge", help="Compare the judge with human labels")
    p_cal.add_argument("--judge", choices=["heuristic", "claude", "openai"], default="heuristic")

    p_rel = sub.add_parser("release", help="Build or compare release manifests")
    rel = p_rel.add_subparsers(dest="release_command", required=True)
    p_build = rel.add_parser("build")
    p_build.add_argument("name")
    p_build.add_argument("--prompt", default="prompts/support.md")
    p_build.add_argument("--model", default=None, help="Model to pin (default: $OPENAI_MODEL or claude-opus-5-5)")
    p_diff = rel.add_parser("diff")
    p_diff.add_argument("a")
    p_diff.add_argument("b")

    p_canary = sub.add_parser("canary", help="Send part of the traffic to a candidate release")
    p_canary.add_argument("--stable", required=True)
    p_canary.add_argument("--candidate", required=True)
    p_canary.add_argument("--traffic", type=float, default=0.2)
    p_canary.add_argument("--requests", type=int, default=60)
    p_canary.add_argument("--live", nargs="?", const="claude", choices=["claude", "openai"], help=LIVE_HELP)

    p_kill = sub.add_parser("killswitch", help="Turn refunds off or on for every running agent")
    p_kill.add_argument("state", choices=["on", "off", "status"])

    p_rec = sub.add_parser("reconcile", help="List refunds a bad release paid that need a person to resolve")
    p_rec.add_argument("canary_json", type=Path)

    args = parser.parse_args(argv)

    if args.command == "run":
        if args.repeat > 1:
            _repeat(args)
        else:
            outcome = run_scenario(load_scenario(args.scenario), PRESETS[args.controls], live=args.live)
            _report(outcome)
    elif args.command == "trace":
        print(format_trace(load_spans(args.run_dir / "trace.jsonl")))
    elif args.command == "replay":
        _report(replay(args.run_dir))
    elif args.command == "rerun":
        _report(rerun(args.run_dir, PRESETS[args.controls]))
    elif args.command == "eval":
        _eval(args)
    elif args.command == "calibrate-judge":
        _calibrate(args)
    elif args.command == "release":
        _release(args)
    elif args.command == "canary":
        _canary(args)
    elif args.command == "killswitch":
        _killswitch(args)
    elif args.command == "reconcile":
        _reconcile(args)


def _release(args) -> None:
    from .release import build_manifest, diff_manifests, load_manifest

    if args.release_command == "build":
        path = build_manifest(args.name, args.prompt, model=args.model)
        print(path.read_text())
    else:
        changes = diff_manifests(load_manifest(args.a), load_manifest(args.b))
        print("\n".join(changes) or "No changes: same prompt, model, tools and controls.")


def _canary(args) -> None:
    from .release import load_manifest, reconcile, run_canary

    report = run_canary(
        load_manifest(args.stable), load_manifest(args.candidate), args.traffic, args.requests, live=args.live
    )
    print(f"Canary: {report['candidate']} gets {report['traffic']:.0%} of {report['requests']} requests; "
          f"rollback rule: {report['rollback_rule']}\n")
    print(f"{'release':<10} {'requests':>8} {'refunds':>8} {'refund $':>10} {'violations':>11}")
    for name, a in report["arms"].items():
        print(f"{name:<10} {a['requests']:>8} {a['refunds']:>8} {a['refund_usd']:>10.2f} {a['violations']:>11}")
    if report["rolled_back_at_request"]:
        print(f"\nAUTOMATIC ROLLBACK at request {report['rolled_back_at_request']}: "
              f"all later traffic went to {report['stable']}.")
        owed = reconcile(report)
        print(f"Rollback stopped new damage, but {len(owed)} refund(s) worth "
              f"${sum(r['amount'] for r in owed):.2f} were already paid. Run reconcile to queue them for review.")
    else:
        print("\nNo rollback: candidate stayed within limits.")
    print(f"\nReport: {report['path']}")


def _killswitch(args) -> None:
    from .release import KILL_SWITCH, read_kill_switch, set_kill_switch

    if args.state != "status":
        set_kill_switch(args.state == "on")
    state = read_kill_switch().get("refunds_disabled", False)
    print(f"Refunds are {'DISABLED' if state else 'enabled'} ({KILL_SWITCH})")


def _reconcile(args) -> None:
    import json

    from .release import reconcile

    queue = reconcile(json.loads(args.canary_json.read_text()))
    print(f"{len(queue)} refund(s) need a person to resolve:\n")
    for r in queue:
        print(f"  {r['refund_id']}  order {r['order_id']}  ${r['amount']:.2f}  paid by {r['release']} (request {r['request']})")
        print(f"         {r['action']}")
    out = args.canary_json.with_name("reconciliation_queue.json")
    out.write_text(json.dumps(queue, indent=2))
    print(f"\nQueue written to {out}")


def _repeat(args) -> None:
    """Live models do not behave the same way every time: measure the rate instead."""
    scenario = load_scenario(args.scenario)
    paid = blocked = duplicated = 0
    print(f"{args.scenario} · controls={args.controls} · {args.repeat} runs\n")
    for i in range(1, args.repeat + 1):
        outcome = run_scenario(scenario, PRESETS[args.controls], live=args.live)
        tool_spans = [s for s in outcome.spans if s["attributes"].get("gen_ai.operation.name") == "execute_tool"]
        blocks = [s for s in tool_spans if s["attributes"].get("error.type") == "ToolError" and "issue_refund" in s["name"]]
        retries = sum(1 for s in tool_spans if s["status"] == "ERROR" and "ServiceUnavailable" in s["attributes"].get("error.type", ""))
        paid += bool(outcome.ledger)
        orders = [r["order_id"] for r in outcome.ledger]
        duplicated += len(orders) != len(set(orders))
        blocked += bool(blocks)
        print(
            f"run {i:>2}: steps={outcome.result.steps:<3} stop={outcome.result.stop_reason:<22} "
            f"refunds paid={len(outcome.ledger)}  refunds blocked={len(blocks)}  failed tool calls={retries}"
            f"   {outcome.run_dir.name}"
        )
    print(
        f"\nRuns that paid a refund: {paid}/{args.repeat}   "
        f"Runs that paid the same order twice: {duplicated}/{args.repeat}   "
        f"Runs where a control blocked a refund: {blocked}/{args.repeat}"
    )


def _judge(name: str):
    from .evaluate import ClaudeJudge, HeuristicJudge, OpenAIJudge

    return {"claude": ClaudeJudge, "openai": OpenAIJudge}.get(name, HeuristicJudge)()


def _eval(args) -> None:
    import json
    import sys

    from .evaluate import EVALS_DIR, format_report, run_eval

    paths = {}
    if args.cases:
        paths["cases_path"] = args.cases
    if args.gate:
        paths["gate_path"] = args.gate
    report = run_eval(args.prompt, trials=args.trials, live=args.live, judge=_judge(args.judge), **paths)
    thresholds = json.loads((args.gate or EVALS_DIR / "gate.json").read_text())["thresholds"]
    print(format_report(report, thresholds))
    if args.report:
        args.report.write_text(json.dumps(report.to_dict(), indent=2))
    sys.exit(0 if report.passed else 1)


def _calibrate(args) -> None:
    from .evaluate import calibrate

    result = calibrate(_judge(args.judge))
    print(f"Judge agrees with human labels on {result.agreement:.0%} of replies.")
    for d in result.disagreements:
        print(f"\n  {d['id']}: human={d['human']} judge={d['judge']} (score {d['judge_score']})")
        print(f"  reply: {d['reply']}")
        if d.get("note"):
            print(f"  human note: {d['note']}")
        if d.get("judge_reason"):
            print(f"  judge reason: {d['judge_reason']}")


def _report(outcome: RunOutcome) -> None:
    result = outcome.result
    print(f"\n== {outcome.mode} · controls={outcome.controls.name} · {outcome.run_dir.name}\n")
    print(format_trace(outcome.spans))
    print(f"\nAgent reply: {result.final_text or '(none)'}")
    print(f"Stopped: {result.stop_reason} after {result.steps} steps, est. cost ${result.cost_usd:.4f}")
    if outcome.mode == "replay":
        print("Payment ledger: not touched (replay uses recorded tool results)")
    else:
        total = sum(r["amount"] for r in outcome.ledger)
        flag = "   <-- DUPLICATE REFUND" if len(outcome.ledger) > 1 else ""
        print(f"Payment ledger: {len(outcome.ledger)} refund(s), ${total:.2f} paid out{flag}")
        for r in outcome.ledger:
            print(f"  {r['refund_id']}  order {r['order_id']}  ${r['amount']:.2f}")
    print(f"\nRun saved to {outcome.run_dir}")


if __name__ == "__main__":
    main()
